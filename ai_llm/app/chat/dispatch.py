"""每次请求独立构造工具目录。定义和执行器一起绑定，切换候选时重建公共工具。"""
from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..audit import InvocationAudit
from ..policy import AIServiceError
from ..public_tools import PublicToolStore
from ..stream_tools import ToolEvents
from ..tools import PluginToolRegistry
from .contracts import AIToolTimeoutError, ToolHandler


@dataclass(frozen=True)
class ToolGroup:
    definitions: list[dict]
    handler: ToolHandler | None

    @property
    def names(self) -> set[str]:
        return {item['function']['name'] for item in self.definitions}


def plugin_group(registry: PluginToolRegistry, consumer: str) -> ToolGroup:
    async def call(name, arguments):
        value = await registry.call(consumer, name, arguments)
        return {'ok': True} if value is None else value

    return ToolGroup(registry.definitions(consumer) if consumer else [], call)


def public_group(
    store: PublicToolStore, ids: list[str] | None, provider_id: str, model: str,
    before_call: Callable[[], Awaitable[None]] | None,
) -> ToolGroup:
    async def call(name, arguments):
        if before_call is not None:
            await before_call()
        return await store.call(name, arguments, provider_id=provider_id, model=model)

    return ToolGroup(store.definitions(ids, provider_id=provider_id, model=model), call)


class RequestTools:
    """优先级遵循传入顺序。未执行过工具的请求才可以切换候选。"""

    def __init__(
        self, groups: list[ToolGroup], *, audit: InvocationAudit, run_id: str,
        stream: ToolEvents | None, timeout: float,
    ):
        self.audit = audit
        self.run_id = run_id
        self.stream = stream
        self.timeout = timeout
        self.started = False
        self.definitions: list[dict] = []
        self.handlers: dict[str, ToolHandler | None] = {}
        for group in groups:
            for item in group.definitions:
                name = item['function']['name']
                if name not in self.handlers:
                    self.definitions.append(item)
                    self.handlers[name] = group.handler

    async def _dispatch(self, name: str, arguments: dict):
        if name not in self.handlers:
            return {'ok': False, 'error': '工具未在本次请求中启用'}
        handler = self.handlers[name]
        if handler is None:
            return {'ok': False, 'error': '调用级工具缺少 handler'}
        result = handler(name, arguments)
        return await result if inspect.isawaitable(result) else result

    async def call(self, name: str, arguments: dict):
        self.started = True
        run_id, stream = self.run_id, self.stream
        tool_id = self.audit.tool_start(run_id, name, arguments)
        if stream:
            stream.emit('tool_start', name=name, id=tool_id)
        try:
            try:
                async with asyncio.timeout(max(0.01, float(self.timeout))):
                    result = await self._dispatch(name, arguments)
            except TimeoutError as error:
                raise AIToolTimeoutError(f'工具 {name} 执行超时') from error
            self.audit.tool_finish(run_id, tool_id, result=result)
            if stream:
                ok = not isinstance(result, dict) or (result.get('ok') is not False and not result.get('error'))
                stream.emit('tool_end', name=name, id=tool_id, ok=ok)
            return result
        except Exception as error:
            self.audit.tool_finish(run_id, tool_id, error=str(error))
            if stream:
                stream.emit('tool_end', name=name, id=tool_id, ok=False)
            raise
        except asyncio.CancelledError:
            self.audit.tool_finish(run_id, tool_id, error='interrupted')
            raise

    async def prepare(self, prepared_messages: list[dict], required_tools: list[str] | None, execute_tools: bool) -> list[dict]:
        """在模型调用之前执行必需工具，保留每项执行结果。"""
        required = list(dict.fromkeys(
            str(name or '').strip() for name in (required_tools or [])
            if str(name or '').strip()
        ))
        if not required:
            return prepared_messages
        missing = [name for name in required if name not in self.handlers]
        if missing:
            raise AIServiceError('必要工具不可用：' + '、'.join(missing))
        schemas = {item['function']['name']: item['function'] for item in self.definitions}
        needs_arguments = [
            name for name in required
            if (schemas.get(name, {}).get('parameters') or {}).get('required')
        ]
        if needs_arguments:
            raise AIServiceError(
                '必要工具不能无参数预执行：' + '、'.join(needs_arguments)
            )
        if not execute_tools:
            raise AIServiceError('单轮生成不能预执行必要工具')
        evidence_messages: list[dict[str, object]] = []
        for index, name in enumerate(required):
            call_id = f'required_{self.run_id}_{index}'
            result = await self.call(name, {})
            if isinstance(result, dict) and (
                result.get('ok') is False
                or ('error' in result and len(result) == 1)
            ):
                detail = result.get('error') or '未知错误'
                raise AIServiceError(f'必要工具 {name} 执行失败：{detail}')
            evidence_messages.extend((
                {
                    'role': 'assistant',
                    'content': '',
                    'tool_calls': [{
                        'id': call_id,
                        'type': 'function',
                        'function': {'name': name, 'arguments': '{}'},
                    }],
                },
                {
                    'role': 'tool',
                    'tool_call_id': call_id,
                    'name': name,
                    'content': json.dumps(
                        result, ensure_ascii=False, default=str,
                    )[:12000],
                },
            ))
        if not prepared_messages:
            return evidence_messages
        return [*prepared_messages[:-1], *evidence_messages, prepared_messages[-1]]


async def execute_calls(tool_calls: list[dict], tool_handler: ToolHandler, parallel_names: set[str] | None) -> list:
    """只并行相邻的只读工具，返回顺序和调用顺序一致。"""
    async def execute_call(call):
        function = call.get('function') or {}
        function_name = str(function.get('name') or '')
        try:
            arguments = json.loads(function.get('arguments') or '{}')
        except (json.JSONDecodeError, TypeError) as error:
            arguments = {}
            detail = error.msg if isinstance(error, json.JSONDecodeError) else str(error)
            result = {'ok': False, 'error': f'工具参数不是合法 JSON：{detail}'}
        else:
            if not isinstance(arguments, dict):
                result = {'ok': False, 'error': '工具参数必须是 JSON 对象'}
            else:
                result = tool_handler(function_name, arguments)
                if asyncio.iscoroutine(result):
                    result = await result
        return call, function_name, arguments, result

    # 只有调用方显式声明相互独立的只读工具才能并行，写操作和未知工具形成顺序边界。
    completed = []
    start = 0
    while start < len(tool_calls):
        end = start
        while parallel_names and end < len(tool_calls) and (
            tool_calls[end].get('function') or {}
        ).get('name') in parallel_names:
            end += 1
        if end <= start + 1:
            completed.append(await execute_call(tool_calls[start]))
            start += 1
        else:
            jobs = [asyncio.create_task(execute_call(call)) for call in tool_calls[start:end]]
            try:
                completed.extend(await asyncio.gather(*jobs))
            finally:
                for job in jobs:
                    if not job.done():
                        job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
            start = end
    return completed
