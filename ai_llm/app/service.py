"""中央 AI 对外入口、生命周期和配置持久化。"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import re
import time
from pathlib import Path

import aiohttp

from . import policy, routing
from .audit import InvocationAudit
from .balance import BalanceReader
from .chat.contracts import AIExecutionIncomplete, AIToolTimeoutError, CompletionValidator, ToolHandler
from .chat.session import ChatMixin
from .configuration import DEFAULT_CONFIG, SECTIONS, normalize_config, prepare_update, revisions
from .media import MediaMixin
from .models import ModelMixin
from .native import NativeMixin
from .native_features.catalog import native_catalog
from .policy import AIProviderError, AIServiceError
from .providers import PROVIDER_TYPES, provider_catalog, provider_paths
from .public_tools import PublicToolStore
from .runtime import AgentRuntime
from .tokens import TokenMixin
from .tools import PluginToolRegistry
from .transport import TransportMixin

# 既有模块和插件直接从 service 导入以下名称。
__all__ = [
    'AIService', 'AIServiceError', 'AIProviderError', 'AIExecutionIncomplete', 'AIToolTimeoutError',
    'ToolHandler', 'CompletionValidator', 'DEFAULT_CONFIG', 'normalize_config', 'PROVIDER_TYPES', 'provider_paths',
]


class AIService(ChatMixin, ModelMixin, MediaMixin, TransportMixin, TokenMixin, NativeMixin):
    """统一服务入口。各能力共用一个运行时、连接池、配置快照和用量账本。"""

    supports_native_ai = True
    supports_parallel_tools = True
    supports_token_counting = True
    supports_model_timeout = True
    supports_stream_timeout = True
    supports_structured_output = True
    supports_model_routing = True
    supports_provider_revisions = True
    supports_public_tool_selection = True
    supports_tool_stream = True
    supports_continuous_tools = True

    def __init__(self, config: dict, save_callback, data_dir: str = ''):
        self._config = normalize_config(config)
        self._revision_key = os.urandom(16)
        self._init_transport(data_dir or '.')
        self._save_callback = save_callback
        self._lock = asyncio.Lock()
        self._chat_session: aiohttp.ClientSession | None = None
        self._cooldowns: dict[tuple[str, str], float] = {}
        self._plain_only: set[tuple[str, str, bool]] = set()
        self._no_stream_options: set[tuple[str, str]] = set()
        self._health: dict[tuple[str, str], dict] = {}
        for provider in self._config.get('providers', []):
            for model, health in (provider.get('health') or {}).items():
                if isinstance(health, dict):
                    self._health[(provider['id'], model)] = copy.deepcopy(health)
        self.tool_registry = PluginToolRegistry()
        self._balance_reader = BalanceReader()
        self.runtime = AgentRuntime(self, data_dir or '.')
        self.public_tools = PublicToolStore(self.runtime.data_dir)
        self._archive_retired_settings(config)
        self.audit = InvocationAudit(data_dir or '.', include_content=self._config.get('audit_include_content', False))
        self._probe_slots = asyncio.Semaphore(3)

    def _archive_retired_settings(self, config: dict) -> None:
        """Preserve removed business settings before the next normalized save."""
        retired = {key: copy.deepcopy(config[key]) for key in ('persona', 'cron_jobs') if key in config}
        if not retired:
            return
        path = Path(self.runtime.data_dir) / 'retired_features.json'
        try:
            with path.open('x', encoding='utf-8') as file:
                json.dump(retired, file, ensure_ascii=False, indent=2)
        except FileExistsError:
            pass

    async def close(self) -> None:
        if self._chat_session is not None:
            await self._chat_session.close()
        await self.runtime.stop()
        await self.public_tools.close()
        self.tool_registry.clear()

    def _chat_http(self) -> aiohttp.ClientSession:
        """复用连接，认证只随当前请求发送，禁止跨请求保存 Cookie。"""
        if self._chat_session is None or self._chat_session.closed:
            self._chat_session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        return self._chat_session

    def register_plugin_tools(
        self, plugin_name: str, tools: list[dict], handler: ToolHandler | None = None,
    ) -> list[str]:
        """以 ai_llm 原生格式为本插件注册私有工具（跨请求生效）。

        tools 为 OpenAI Chat Completions 格式定义；handler 签名为
        ``handler(name, arguments)``。工具只对本插件发起的请求可见。
        """
        return self.tool_registry.register(plugin_name, tools, handler)

    def unregister_plugin_tools(self, plugin_name: str) -> None:
        """注销插件注册的全部工具（供插件停止时调用）。"""
        self.tool_registry.unregister(str(plugin_name or '').strip())

    def plugin_tool_snapshot(self) -> dict[str, list[str]]:
        """返回 {插件名: [工具名]} 快照（管理面板用）。"""
        return self.tool_registry.snapshot()

    async def provider_balances(self) -> dict:
        providers = copy.deepcopy(self._config['providers'])
        results = await asyncio.gather(*(self._balance_reader.read(item) for item in providers))
        return {item['id']: result for item, result in zip(providers, results, strict=True)}

    def model_tool_catalog(self, *, consumer_plugin: str = '') -> list[dict]:
        """Only centrally installed public tools; never publish plugin registrations."""
        return self.public_tools.catalog()

    def model_tool_definitions(self, selected=None, *, consumer_plugin: str = '', context: dict | None = None) -> list[dict]:
        context = context or {}
        provider = self._provider(str(context.get('provider_id') or '')) or {}
        return self.public_tools.definitions(selected, provider_id=provider.get('id', ''),
                                             model=str(context.get('model') or provider.get('model') or ''))

    async def call_model_tool(self, name: str, arguments: dict, *, consumer_plugin: str = '', context: dict | None = None):
        context = context or {}
        provider = self._provider(str(context.get('provider_id') or '')) or {}
        return await self.public_tools.call(name, arguments, provider_id=provider.get('id', ''),
                                            model=str(context.get('model') or provider.get('model') or ''))

    async def create_public_tool(
        self, requirement: str, *, consumer_plugin: str = '', provider_id: str = '', model: str = '',
        tool_id: str = '', provider_ids: list[str] | None = None, models: list[str] | None = None,
    ) -> dict:
        """Let a plugin ask AI to author and persist a new public Agent tool.

        Returns the saved tool with id/function_name/origin. Generation never runs
        code, publishes private registrations, enables tools or overwrites an ID.
        Omitted tool_id allows automatic suffixes when the generated ID is taken.
        """
        if not isinstance(requirement, str) or not requirement.strip():
            raise ValueError('请描述需要创建的工具')
        if not isinstance(consumer_plugin, str) or len(consumer_plugin.strip()) > 128:
            raise ValueError('consumer_plugin 应为不超过 128 字符的插件名')
        consumer_plugin = consumer_plugin.strip()
        for label, value in (('provider_ids', provider_ids), ('models', models)):
            if value is not None and (not isinstance(value, list) or any(not isinstance(item, str) for item in value)):
                raise ValueError(f'{label} 必须是字符串数组')
        if tool_id:
            tool_id = await asyncio.to_thread(self.public_tools.require_available_id, tool_id)
        result = await self.complete(
            [{'role': 'user', 'content': str(requirement)[:12000]}], provider_id=provider_id, model=model,
            system_prompt=(
                '你是 AI LLM 服务的 Python 工具作者。根据需求输出一个 JSON 对象，不要 Markdown。'
                '字段：id（字母开头，仅字母数字下划线，最长48字符），name，description，'
                'parameters（OpenAI object JSON Schema），code（完整 Python 源码字符串），'
                'config（默认配置对象），timeout（1到120秒）。'
                '源码必须定义 run(arguments, config)，允许 async def。只使用 Python 标准库。'
                '函数返回可 JSON 序列化的结果，不读取机器人平台、环境变量或模型接口密钥。'
                '不要捏造 API Key；需要的外部凭据通过 config 参数配置。'
                '保持用途明确，不创建后台进程、自动安装依赖或无限循环。'
            ), max_tokens=6000, temperature=0.2, prepare_context=False,
            enable_public_tools=False, include_plugin_tools=False, enable_runtime_tools=False,
            consumer_plugin=consumer_plugin or 'ai_llm_tool_author',
        )
        raw = str(result.get('text') or '').strip()
        if raw.startswith('```'):
            raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw)
        try:
            item = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError('AI 未返回有效工具 JSON，请重试或手动编辑') from error
        if not isinstance(item, dict):
            raise ValueError('AI 返回的工具必须是 JSON 对象')
        if tool_id:
            item['id'] = tool_id
        item['enabled'] = False
        item['provider_ids'] = provider_ids or []
        item['models'] = models or []
        item['origin'] = {
            'kind': 'ai', 'plugin': consumer_plugin,
            'provider_id': str(result.get('provider_id') or provider_id),
            'model': str(result.get('model') or model), 'created_at': int(time.time()),
        }
        saved = await asyncio.to_thread(self.public_tools.save_generated, item, fixed_id=bool(tool_id))
        return {**saved, 'key': saved['id'], 'function_name': 'tool_' + saved['id']}


    def config(self, *, public: bool = False, section: str = '') -> dict:
        section = str(section or '').strip().lower()
        fields = SECTIONS.get(section)
        result = (
            {key: copy.deepcopy(self._config.get(key)) for key in fields}
            if fields is not None else copy.deepcopy(self._config)
        )
        if section == 'overview':
            providers = self._config.get('providers', [])
            enabled = [item for item in providers if item.get('enabled')]
            result['metrics'] = {
                'providers': len(enabled),
                'models': sum(
                    len(set(item.get('models', [])) - set(item.get('disabled_models', [])))
                    for item in enabled
                ),
            }
        elif section == 'logs':
            result['providers'] = [
                {'id': item.get('id'), 'name': item.get('name')}
                for item in self._config.get('providers', [])
            ]
        if public and fields and section != 'test':
            result['revisions'] = revisions(self._config, section, self._revision_key)
        if public and section == 'providers':
            result['provider_catalog'] = provider_catalog()
            result['routing_catalog'] = {'tasks': list(routing.TASKS), 'features': list(routing.FEATURES)}
        if public and section == 'operations':
            result['native_catalog'] = native_catalog()
        if public and section != 'logs':
            for provider in result.get('providers') or []:
                provider['api_key_set'] = bool(provider.get('api_key'))
                provider['api_key'] = '********' if provider['api_key_set'] else ''
                for key in provider.get('key_pool', []):
                    key['api_key_set'] = bool(key['api_key'])
                    key['api_key'] = '********'
                saved_health = provider.get('health', {})
                for model in provider['models']:
                    live = self._health.get((provider['id'], model), {})
                    saved = saved_health.get(model, {})
                    health = live if live.get('checked_at', 0) >= saved.get('checked_at', 0) else saved
                    if health:
                        provider.setdefault('health', {})[model] = copy.deepcopy(health)
            for server in (result.get('mcp') or {}).get('servers', []):
                headers = server.get('headers', {})
                server['headers_set'] = bool(headers)
                server['headers'] = {key: '********' for key in headers}
            if fields is None:
                result['runtime_status'] = self.runtime.status()
                result['public_tools'] = self.public_tools.catalog()
            elif section == 'overview':
                result['runtime_status'] = self.runtime.status(details=False)
        return result

    async def save(self, incoming: dict, *, section: str = '', panel: bool = False) -> dict:
        async with self._lock:
            value = copy.deepcopy(incoming) if isinstance(incoming, dict) else {}
            prepare_update(self._config, value, section, self._revision_key, panel=panel)
            self._archive_retired_settings(value)
            old = {item['id']: item for item in self._config['providers']}
            reset = set()
            for provider in value.get('providers', []):
                previous = old.get(str(provider.get('id') or ''))
                if provider.pop('clear_api_key', False) is True:
                    provider['api_key'] = ''
                elif previous and provider.get('api_key') in ('', '********') and (panel or provider.get('api_key_set')):
                    provider['api_key'] = previous.get('api_key', '')
                elif provider.get('api_key') == '********':
                    raise ValueError('请重新填写主密钥')
                provider.pop('api_key_set', None)
                if previous:
                    policy.restore_keys(provider, previous)
                    changed = not policy.same_connection(previous, {**previous, **provider})
                    catalog_changed = provider.get('models_path', previous['models_path']) != previous['models_path']
                    for key in ('health', 'capabilities', 'model_windows'):
                        provider[key] = {} if changed or (key == 'model_windows' and catalog_changed) else previous.get(key, {})
                    if changed:
                        reset.add(previous['id'])
            old_servers = {
                item.get('id'): item for item in self._config.get('mcp', {}).get('servers', [])
            }
            for server in (value.get('mcp') or {}).get('servers', []) if isinstance(value.get('mcp'), dict) else []:
                previous = old_servers.get(server.get('id'), {})
                headers = server.get('headers', {})
                if not isinstance(headers, dict):
                    raise ValueError('MCP 请求头应为 JSON 对象')
                for name, header in headers.items():
                    if header == '********':
                        if name not in previous.get('headers', {}):
                            raise ValueError('请求头名称或服务 ID 已更改，请重新填写对应的值')
                        headers[name] = previous['headers'][name]
                server.pop('headers_set', None)
            merged = copy.deepcopy(self._config)
            merged.update(value)
            normalized = normalize_config(merged)
            self._save_callback(normalized)
            if normalized['mcp'] != self._config['mcp']:
                self.runtime.invalidate_mcp_tools()
            self._config = normalized
            reset.update(set(old) - {p['id'] for p in normalized['providers']})
            for provider_id in reset:
                if provider_id in self._gates:
                    self._gates[provider_id].cooldowns.clear()
            models = {(p['id'], m) for p in self._config['providers'] for m in p['models']}
            self._health = {k: v for k, v in self._health.items() if k in models and k[0] not in reset}
            self._cooldowns = {k: v for k, v in self._cooldowns.items() if k in models and k[0] not in reset}
            self._plain_only.clear()
            self._no_stream_options.clear()
            self.audit.set_include_content(self._config.get('audit_include_content', False))
            return self.config(public=True, section=section)
