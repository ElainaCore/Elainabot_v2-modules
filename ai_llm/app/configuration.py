"""中央配置默认值及规范化。不依赖运行中的服务实例。"""
from __future__ import annotations

import copy
import hashlib
import json
import uuid
from typing import TypedDict
from urllib.parse import urlsplit

from . import policy, routing
from .inference import DEFAULT_EFFORT, DEFAULT_TIER, normalize_inference
from .providers import _PROVIDER_PATH_DEFAULTS, PROVIDER_TYPES


class _ConfigDefaults(TypedDict):
    enabled: bool
    active_provider: str
    auto_switch: bool
    native: dict
    budgets: list[dict]
    smart_routing: bool
    task_routes: dict
    auto_fetch_models: bool
    request_timeout: int
    reasoning_effort: str
    service_tier: str
    temperature: float
    max_tokens: int
    max_tool_rounds: int
    runtime_prompt: str
    audit_include_content: bool
    context: dict[str, float]
    skills: dict[str, bool | list[str]]
    mcp: dict[str, bool | list[dict]]
    providers: list[dict]


DEFAULT_CONFIG: _ConfigDefaults = {
    'enabled': True,
    'active_provider': 'ytea',
    'auto_switch': True,
    'native': {},
    'budgets': [],
    'smart_routing': True,
    'task_routes': {},
    'auto_fetch_models': True,
    'request_timeout': 120,
    'reasoning_effort': DEFAULT_EFFORT,
    'service_tier': DEFAULT_TIER,
    'temperature': 0.7,
    'max_tokens': 8192,
    'max_tool_rounds': 6,
    'runtime_prompt': '',
    'audit_include_content': False,
    'context': {
        'max_tokens': 65536,
        'max_turns': 30,
        'compress_enabled': True,
        'keep_recent_ratio': 0.25,
    },
    'skills': {'enabled': True, 'enabled_ids': []},
    'mcp': {'enabled': False, 'servers': []},
    'providers': [
        {
            'id': 'ytea',
            'name': 'YTea',
            'api_type': 'openai_compatible',
            'base_url': 'https://api.ytea.top/v1',
            'api_key': '',
            'model': '',
            'models': [],
            'model_priority': [],
            'disabled_models': [],
            'model_priority_enabled': True,
            'priority': 100,
            'enabled': True,
            'builtin': True,
        }
    ],
}


SECTIONS = {
    'overview': (
        'enabled', 'auto_switch', 'auto_fetch_models', 'request_timeout', 'temperature',
        'max_tokens', 'max_tool_rounds', 'reasoning_effort', 'service_tier', 'audit_include_content',
    ),
    'providers': ('active_provider', 'providers', 'smart_routing', 'task_routes'),
    'operations': ('providers', 'native', 'budgets'),
    'context': ('runtime_prompt', 'context'),
    'skills': ('skills',),
    'mcp': ('mcp',),
    'test': ('active_provider', 'providers'),
    'logs': (),
}


_REQUIRED_FIELDS = {
    'context': frozenset(DEFAULT_CONFIG['context']),
    'skills': frozenset(DEFAULT_CONFIG['skills']),
    'mcp': frozenset(DEFAULT_CONFIG['mcp']),
}


class ConfigConflictError(ValueError):
    """本次编辑基于已过期的配置。"""


def revisions(config: dict, section: str, key: bytes) -> dict:
    """按实际编辑单元生成版本。测活、能力探测及窗口统计不应使表单失效。"""
    def version(value):
        content = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        return hashlib.blake2s(content, key=key, digest_size=16).hexdigest()

    if section == 'providers':
        result = {
            'active_provider': version(config['active_provider']),
            'routing': version([config['smart_routing'], config['task_routes']]),
        }
        for item in config['providers']:
            result['provider:' + item['id']] = version({
                k: v for k, v in item.items() if k not in ('health', 'capabilities', 'model_windows')
            })
        return result
    if section == 'operations':
        return {k: version(config[k]) for k in ('native', 'budgets')}
    if section in ('overview', 'context', 'skills', 'mcp'):
        return {section: version([config[k] for k in SECTIONS[section]])}
    return {}


def _validate_address(item):
    if not isinstance(item, dict) or not str(item.get('id') or '').strip():
        raise ValueError('接口标识不能为空')
    address = str(item.get('base_url') or '').strip()
    url = urlsplit(address)
    if url.scheme not in ('http', 'https') or not url.hostname or any(ch.isspace() for ch in address):
        raise ValueError('请填写完整的 HTTP 或 HTTPS 接口地址')


def prepare_update(config: dict, changes: dict, section: str, key: bytes, *, panel: bool) -> None:
    """在配置锁内校验编辑版本，并用当前列表合并单卡操作。"""
    expected = changes.pop('revisions', None)
    single = 'provider' in changes or 'delete_provider_id' in changes
    if panel:
        allowed = set(SECTIONS.get(section, ()))
        if section == 'providers':
            allowed.update(('provider', 'delete_provider_id'))
        elif section == 'operations':
            allowed.discard('providers')
        if section in ('test', 'logs') or not changes or not set(changes) <= allowed:
            raise ValueError('配置分区或字段无效，请刷新后重试')
        if section not in ('providers', 'operations') and not allowed <= set(changes):
            raise ValueError('当前分区配置不完整，请刷新后重试')
        if section == 'overview' and (not changes['max_tokens'] or not changes['request_timeout'] or not changes['max_tool_rounds']):
            raise ValueError('请填写完整的输出、超时和工具轮次设置')
        if section == 'providers' and ('smart_routing' in changes) != ('task_routes' in changes):
            raise ValueError('智能路由配置不完整')
        if section in _REQUIRED_FIELDS:
            required = _REQUIRED_FIELDS[section]
            if not isinstance(changes.get(section), dict) or not required <= set(changes[section]):
                raise ValueError('当前分区配置不完整，请刷新后重试')
        for name in ('task_routes', 'native'):
            if name in changes and not isinstance(changes[name], dict):
                raise ValueError('配置格式无效，请刷新后重试')
        if 'budgets' in changes and not isinstance(changes['budgets'], list):
            raise ValueError('预算必须为列表')
    scopes = set()
    if section == 'providers':
        if 'active_provider' in changes:
            scopes.add('active_provider')
        if 'smart_routing' in changes or 'task_routes' in changes:
            scopes.add('routing')
    elif section == 'operations':
        scopes.update(set(changes) & {'native', 'budgets'})
    elif section:
        scopes.add(section)

    existing = {p['id']: p for p in config['providers']}
    if single:
        if section != 'providers' or 'providers' in changes or ('provider' in changes and 'delete_provider_id' in changes):
            raise ValueError('每次只能修改或删除一个接口')
        if 'provider' in changes:
            item = changes.pop('provider')
            _validate_address(item)
            if panel and not {'name', 'models', 'enabled', 'api_type'} <= set(item):
                raise ValueError('接口配置不完整，请刷新后重试')
            pid = item['id'] = str(item['id']).strip()
            existing[pid] = {**existing.get(pid, {}), **item}
        else:
            pid = str(changes.pop('delete_provider_id') or '').strip()
            if pid not in existing:
                raise ConfigConflictError('接口已移除，请刷新后重试')
            if len(existing) == 1:
                raise ValueError('至少保留一个接口')
            del existing[pid]
        scopes.add('provider:' + pid)
        changes['providers'] = copy.deepcopy(list(existing.values()))
    elif 'providers' in changes:
        providers = changes['providers']
        if not isinstance(providers, list) or not providers:
            raise ValueError('至少保留一个接口')
        for item in providers:
            if not panel and isinstance(item, dict) and not item.get('id'):
                item['id'] = uuid.uuid4().hex[:8]
            _validate_address(item)
        ids = {str(item['id']).strip() for item in providers}
        if len(ids) != len(providers):
            raise ValueError('接口标识不能重复')
        if panel and not set(existing) <= ids:
            raise ValueError('请通过接口卡片的删除按钮移除接口')
        scopes.update('provider:' + pid for pid in ids)
    if panel or single or expected is not None:
        current = revisions(config, section, key)
        if not isinstance(expected, dict) or any(expected.get(scope) != current.get(scope, '') for scope in scopes):
            raise ConfigConflictError('此设置已被其他页面更改，请刷新后重试')


def normalize_config(value: dict | None) -> dict:
    incoming = value if isinstance(value, dict) else {}
    result = {key: copy.deepcopy(incoming.get(key, default)) for key, default in DEFAULT_CONFIG.items()}
    result.update(normalize_inference(result.get('reasoning_effort'), result.get('service_tier')))
    policy.normalize_operations(result)
    providers = result.get('providers')
    if not isinstance(providers, list) or not providers:
        providers = copy.deepcopy(DEFAULT_CONFIG['providers'])
    seen = set()
    normalized = []
    for raw in providers:
        if not isinstance(raw, dict):
            continue
        item = copy.deepcopy(raw)
        item['id'] = str(item.get('id') or uuid.uuid4().hex[:8]).strip()
        if not item['id'] or item['id'] in seen:
            continue
        seen.add(item['id'])
        item['name'] = str(item.get('name') or item['id']).strip()
        api_type = str(item.get('api_type') or 'openai_compatible').strip().lower()
        item['api_type'] = api_type if api_type in PROVIDER_TYPES else 'openai_compatible'
        item['base_url'] = str(item.get('base_url') or '').strip().rstrip('/')
        item['api_key'] = str(item.get('api_key') or '').strip()
        policy.normalize_provider(item)
        item['model'] = str(item.get('model') or '').strip()
        item.update(normalize_inference(item.get('reasoning_effort'), item.get('service_tier'), inherit=True))
        item['enabled'] = bool(item.get('enabled', True))
        item['builtin'] = bool(item.get('builtin', False))
        item['priority'] = min(10000, max(0, int(item.get('priority', 100))))
        item['model_priority_enabled'] = bool(item.get('model_priority_enabled', True))
        for key, default in _PROVIDER_PATH_DEFAULTS.items():
            path = str(item.get(key) or '').strip()[:256]
            # Old versions persisted generic defaults; blank now means type-aware automatic routing.
            if path == default and not item.get('custom_paths'):
                path = ''
            if path and (not path.startswith('/') or path.startswith('//') or '?' in path or '#' in path):
                raise ValueError('自定义请求路径必须以单个 / 开头，不包含查询参数或域名')
            item[key] = path
        item['balance_enabled'] = bool(item.get('balance_enabled', True))
        item['custom_paths'] = True
        models = item.get('models', [])
        if not isinstance(models, list):
            models = []
        models = list(dict.fromkeys(str(model).strip() for model in models if str(model).strip()))[:1000]
        if item['model'] and item['model'] not in models:
            models.insert(0, item['model'])
        if not item['model'] and models:
            item['model'] = models[0]
        priority = item.get('model_priority', [])
        if not isinstance(priority, list):
            priority = []
        priority = list(dict.fromkeys(str(model).strip() for model in priority if str(model).strip()))
        priority.extend(model for model in models if model not in priority)
        disabled = item.get('disabled_models', [])
        if not isinstance(disabled, list):
            disabled = []
        item['disabled_models'] = [str(model) for model in disabled if str(model) in models]
        item['models'] = models
        item['model_priority'] = priority[:1000]
        item['capabilities'] = routing.capabilities(item.get('capabilities', {}), models)
        saved_health = item.get('health', {})
        if isinstance(saved_health, dict):
            item['health'] = {
                str(model): {
                    'ok': bool(value.get('ok', False)),
                    'error': str(value.get('error') or '')[:160],
                    'checked_at': int(value.get('checked_at', 0) or 0),
                    'latency_ms': int(value.get('latency_ms', 0) or 0),
                    'reply': str(value.get('reply') or '')[:200],
                    'warning': str(value.get('warning') or '')[:200],
                }
                for model, value in saved_health.items()
                if isinstance(value, dict) and str(model) in models
            }
        else:
            item['health'] = {}
        if item['base_url']:
            normalized.append(item)
    if not normalized:
        # 兼容旧文件中仅存空地址的情况，默认接口也要补全密钥池等新字段。
        return normalize_config({**incoming, 'providers': DEFAULT_CONFIG['providers']})
    result['providers'] = normalized
    enabled = [item for item in normalized if item['enabled']]
    if result.get('active_provider') not in {item['id'] for item in enabled}:
        result['active_provider'] = (enabled or normalized)[0]['id']
    result['enabled'] = bool(result.get('enabled', True))
    result['smart_routing'] = bool(result.get('smart_routing', True))
    result['task_routes'] = routing.task_routes(result.get('task_routes', {}))
    result['auto_switch'] = bool(result.get('auto_switch', True))
    result['auto_fetch_models'] = bool(result.get('auto_fetch_models', True))
    result['request_timeout'] = min(600, max(5, int(result.get('request_timeout', 120))))
    result['temperature'] = min(2.0, max(0.0, float(result.get('temperature', 0.7))))
    result['max_tokens'] = min(131072, max(1, int(result.get('max_tokens', 8192))))
    result['max_tool_rounds'] = min(20, max(1, int(result.get('max_tool_rounds', 6))))
    result['runtime_prompt'] = str(result.get('runtime_prompt') or '')[:30000]
    result['audit_include_content'] = bool(result.get('audit_include_content', False))
    context = result.get('context')
    if not isinstance(context, dict):
        context = {}
    result['context'] = {
        'max_tokens': min(2_000_000, max(0, int(context.get('max_tokens', 65536)))),
        'max_turns': min(1000, max(0, int(context.get('max_turns', 30)))),
        'compress_enabled': bool(context.get('compress_enabled', True)),
        'keep_recent_ratio': min(0.8, max(0.1, float(context.get('keep_recent_ratio', 0.25)))),
    }
    skills = result.get('skills')
    if not isinstance(skills, dict):
        skills = {}
    enabled_ids = skills.get('enabled_ids', [])
    result['skills'] = {
        'enabled': bool(skills.get('enabled', True)),
        'enabled_ids': list(dict.fromkeys(
            str(item).strip() for item in enabled_ids if str(item).strip()
        ))[:200] if isinstance(enabled_ids, list) else [],
    }
    mcp = result.get('mcp')
    if not isinstance(mcp, dict):
        mcp = {}
    servers = []
    for raw in mcp.get('servers', []) if isinstance(mcp.get('servers'), list) else []:
        if not isinstance(raw, dict):
            continue
        server = {
            'id': str(raw.get('id') or uuid.uuid4().hex[:8]).strip()[:64],
            'name': str(raw.get('name') or raw.get('id') or 'MCP').strip()[:100],
            'endpoint': str(raw.get('endpoint') or '').strip()[:1000],
            'headers': {
                str(key)[:64]: str(val)[:2000]
                for key, val in (raw.get('headers') or {}).items()
            } if isinstance(raw.get('headers'), dict) else {},
            'timeout': min(60, max(5, int(raw.get('timeout', 20)))),
            'enabled': bool(raw.get('enabled', True)),
        }
        if server['id']:
            servers.append(server)
    result['mcp'] = {'enabled': bool(mcp.get('enabled', False)), 'servers': servers[:50]}
    return result
