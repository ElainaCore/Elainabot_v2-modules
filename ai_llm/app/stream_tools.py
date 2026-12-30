"""汇集各协议的流式工具分片，工具只在本轮结束后交给统一执行器。"""
from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator, Callable, Coroutine


class ToolEvents:
    """把普通工具循环的进度和最终文本传给流式调用方，退出时一并停止生产任务。"""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.visible = False
        self.run_id = ''
        self.on_first_delta: Callable[[], None] | None = None

    def emit(self, kind: str, **values):
        if kind == 'delta' and not self.visible:
            self.visible = True
            if self.on_first_delta is not None:
                self.on_first_delta()
        self.queue.put_nowait({'type': kind, 'run_id': self.run_id, **values})

    async def events(self, call: Coroutine) -> AsyncGenerator[dict, None]:
        task = asyncio.create_task(call)
        task.add_done_callback(lambda _: self.queue.put_nowait(None))
        try:
            while (event := await self.queue.get()) is not None:
                yield event
            result = await task
            # 不支持流式工具调用的接口仍能经由同一工具循环返回最终正文。
            if not self.visible and result.get('text'):
                yield {'type': 'delta', 'run_id': self.run_id, 'text': result['text']}
            yield {
                'type': 'done', 'run_id': self.run_id, 'usage': result.get('usage') or {},
                **({'structured': result['structured']} if 'structured' in result else {}),
            }
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class ToolCallStream:
    """一轮模型请求的暂存区。保留调用 ID、推理状态和原生签名，不对外发送参数。"""

    def __init__(self) -> None:
        self.calls: dict[int, dict] = {}
        self.state: dict = {}
        self.items: dict[int, dict] = {}
        self.parts: list[dict] = []
        self.finished = False
        self.truncated = False
        self.sse = False

    def _call(
        self, index: int, call_id: str | None = '', name: str | None = '',
        arguments: str | None = '', *, replace=False,
    ):
        if index < 0 or (index not in self.calls and len(self.calls) >= 8):
            raise ValueError('单轮工具调用数量超过限制')
        item = self.calls.setdefault(index, {
            'id': '', 'type': 'function', 'function': {'name': '', 'arguments': ''},
        })
        if call_id:
            if item['id'] and item['id'] != call_id:
                raise ValueError('流式工具调用 ID 发生变化')
            item['id'] = call_id
        fn = item['function']
        if name:
            fn['name'] = name if replace else fn['name'] + name
        if arguments:
            fn['arguments'] = arguments if replace else fn['arguments'] + arguments

    def chat(self, delta: dict, reason=None):
        if reason:
            self.finished = True
            self.truncated |= reason not in {'stop', 'tool_calls', 'function_call'}
        for key in ('reasoning_content', 'encrypted_content'):
            if isinstance(delta.get(key), str):
                self.state[key] = self.state.get(key, '') + delta[key]
        if isinstance(delta.get('reasoning_details'), list):
            self.state.setdefault('reasoning_details', []).extend(delta['reasoning_details'])
        for i, call in enumerate(delta.get('tool_calls') or []):
            fn = call.get('function') or {}
            self._call(int(call.get('index', i)), call.get('id'), fn.get('name'), fn.get('arguments'))

    def responses(self, event: dict):
        kind = event.get('type')
        idx = int(event.get('output_index') or 0)
        if kind in ('response.output_item.added', 'response.output_item.done'):
            item = event.get('item') or {}
            self.items[idx] = item
            if item.get('type') == 'function_call':
                self._call(idx, item.get('call_id'), item.get('name'), item.get('arguments'), replace=True)
        elif kind == 'response.function_call_arguments.delta':
            self._call(idx, arguments=event.get('delta'))
        elif kind == 'response.function_call_arguments.done':
            self._call(idx, arguments=event.get('arguments'), replace=True)
        elif kind in ('response.completed', 'response.incomplete'):
            self.finished = True
            self.truncated = kind == 'response.incomplete'
            items = (event.get('response') or {}).get('output') or []
            if any(item.get('type') == 'function_call' for item in items):
                previous = {call['id']: call['function'] for call in self.calls.values()}
                self.items = dict(enumerate(items))
                self.calls.clear()
                for i, item in self.items.items():
                    if item.get('type') == 'function_call':
                        args = item.get('arguments') or previous.get(item['call_id'], {}).get('arguments')
                        self._call(i, item['call_id'], item['name'], args)

    def gemini(self, candidate: dict):
        reason = candidate.get('finishReason')
        if reason:
            self.finished = True
            self.truncated |= reason != 'STOP'
        for part in (candidate.get('content') or {}).get('parts') or []:
            self.parts.append(part)
            fn = part.get('functionCall')
            if fn:
                if 'partialArgs' in fn or fn.get('willContinue'):
                    raise ValueError('未请求分段参数，不能执行未完成的 Gemini 调用')
                self._call(len(self.calls), fn.get('id') or 'gemini_' + uuid.uuid4().hex,
                           fn.get('name'), json.dumps(fn.get('args', {}), ensure_ascii=False))

    def message(self) -> dict:
        if not self.finished or self.truncated:
            raise ValueError('工具调用流中断，未执行工具')
        calls = [self.calls[i] for i in sorted(self.calls)]
        if len({call['id'] for call in calls}) != len(calls):
            raise ValueError('工具调用 ID 重复')
        for call in calls:
            if not call['id'] or not call['function']['name']:
                raise ValueError('工具调用缺少 ID 或名称')
            # 并行调用在执行第一个工具之前就要验证整批参数，避免只完成一半。
            try:
                arguments = json.loads(call['function']['arguments'] or '{}')
            except (ValueError, TypeError) as error:
                raise ValueError('工具调用参数不完整') from error
            if not isinstance(arguments, dict):
                raise ValueError('工具调用参数必须是对象')
        if self.parts:
            self.state['_gemini_parts'] = self.parts
        if self.items:
            for index, call in self.calls.items():
                self.items[index] = {
                    **self.items.get(index, {}), 'type': 'function_call',
                    'call_id': call['id'], **call['function'],
                }
            self.state['_response_output'] = [self.items[i] for i in sorted(self.items)]
        return {'role': 'assistant', 'content': '', 'tool_calls': calls, **self.state}
