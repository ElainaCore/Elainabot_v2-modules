"""向单一候选发起请求，共用参数兼容策略、流处理与用量记录。"""
from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import TYPE_CHECKING, Any

import aiohttp

from .. import routing
from ..inference import apply_inference, repair_parameters
from ..policy import AIProviderError
from ..providers import _provider_endpoint, _provider_headers, _provider_payload, provider_spec
from ..providers.chat import _adapt_chat_payload, completion_message
from ..providers.stream import _stream_parts
from ..stream_tools import ToolCallStream, ToolEvents
from ..tokens import cache_options
from ..tool_context import context_overflow
from .contracts import AIExecutionIncomplete
from .output import _HiddenReasoningFilter, _ResponseFormat


class ChatClientMixin:
    if TYPE_CHECKING:
        _config: dict
        _plain_only: set
        _no_stream_options: set
        _request_owners: dict
        _current_provider: Any
        _observe: Any
        _model_health: Any
        _fit_tokens: Any
        _managed_post: Any
        _native_usage: Any
        _response_key: Any
        audit: Any

    def _response_format(
        self, provider: dict, model: str, tools: bool,
        schema: dict | None, text_field: str, allow_text: bool,
    ) -> _ResponseFormat | None:
        if schema is None:
            if text_field or allow_text:
                raise ValueError('response_text_field 和 allow_text_fallback 需要 response_schema')
            return None
        known = provider.get('capabilities', {}).get(model, {})
        if allow_text and ((provider['id'], model, tools) in self._plain_only or known.get('structured') is False):
            return None
        return _ResponseFormat(schema, text_field, allow_text)

    def _fallback_format(self, provider: dict, payload: dict, output: _ResponseFormat | None, error: str) -> bool:
        """仅在接口明确拒绝格式参数、尚未生成内容时兼容一次，保留工具与等待预算。"""
        if not output or 'response_format' not in payload:
            return False
        if not routing.unsupported(error, 'structured'):
            return False
        if not payload.get('tools'):
            self._observe(provider, payload['model'], structured=False)
        if not output.allow_text:
            return False
        if self._current_provider(provider):
            self._plain_only.add((provider['id'], payload['model'], bool(payload.get('tools'))))
        payload.pop('response_format')
        return True

    async def _request(self, provider: dict, payload: dict, run_id: str = '') -> dict:
        adapted = _adapt_chat_payload(provider, payload)
        if run_id:
            cache_options(provider, adapted, self._request_owners.get(run_id))
        while True:
            try:
                return await self._request_once(provider, adapted, run_id)
            except AIProviderError as error:
                detail = str(error)
                if context_overflow(error) or not detail.startswith(('HTTP 400:', 'HTTP 422:')):
                    raise
                if run_id and routing.unsupported(detail, 'reasoning'):
                    self._observe(provider, payload['model'], reasoning=False)
                previous_keys = adapted.keys() & payload.keys()
                if not repair_parameters(adapted, detail):
                    raise
                # 后续工具轮次沿用本次兼容处理，不修改调用方消息或其他候选的设置。
                for key in previous_keys - adapted.keys():
                    if key != 'max_tokens':
                        payload.pop(key, None)

    async def _request_once(self, provider: dict, payload: dict, run_id: str = '') -> dict:
        headers = _provider_headers(provider, content_type='application/json')
        input_tokens = await self._fit_tokens(provider, payload, run_id)
        request_payload = _provider_payload(provider, payload)
        endpoint = _provider_endpoint(
            provider, 'chat_path', model=str(payload.get('model') or ''),
        )
        timeout = aiohttp.ClientTimeout(total=self._config['request_timeout'])
        body = json.dumps(request_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        attempt_id = self.audit.attempt_start(
            run_id, provider, str(payload.get('model') or ''), payload, request_bytes=len(body), endpoint=endpoint,
        ) if run_id else ''
        started = time.perf_counter()
        try:
            async with self._managed_post(
                provider, endpoint, headers=headers, data=body, timeout=timeout,
                model=payload['model'], operation='chat', run_id=run_id, consumer_plugin='' if run_id else 'admin',
                input_tokens=input_tokens, output_tokens=payload.get('max_tokens') or payload.get('max_completion_tokens') or 0,
            ) as response:
                first_byte_ms = round((time.perf_counter() - started) * 1000)
                raw = await response.text()
                if response.status < 200 or response.status >= 300:
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='error', http_status=response.status,
                            response=raw, error=f'HTTP {response.status}', ttfb_ms=first_byte_ms,
                            response_headers=dict(response.headers),
                        )
                    raise AIProviderError(f'HTTP {response.status}: {raw[:300]}')
        except (aiohttp.ClientError, TimeoutError) as error:
            if run_id:
                self.audit.attempt_finish(
                    run_id, attempt_id, status='error', http_status=None, error=str(error) or type(error).__name__,
                )
            raise
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise AIProviderError('接口返回的 JSON 必须是对象')
            if data.get('error'):
                raise AIProviderError(str(data['error'])[:300])
            try:
                reasoning = routing.has_reasoning(data)
                data = provider_spec(provider['api_type']).protocol.decode(data)
                completion_message(data)
            except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
                raise AIProviderError('接口返回了无效的模型响应') from exc
            if reasoning:
                data['_reasoning_observed'] = True
                if run_id:
                    self._observe(provider, payload['model'], reasoning=True)
            await self._native_usage(
                provider, payload['model'], 'chat', self._request_owners.get(run_id, 'admin'),
                data.get('usage') or {}, key_id=self._response_key(response),
            )
        except (json.JSONDecodeError, AIProviderError) as error:
            if run_id:
                self.audit.attempt_finish(
                    run_id, attempt_id, status='error', http_status=response.status,
                    response=raw, error=str(error) if isinstance(error, AIProviderError) else 'invalid JSON', ttfb_ms=first_byte_ms,
                    response_headers=dict(response.headers),
                )
            if isinstance(error, AIProviderError):
                raise
            raise AIProviderError('接口返回了无效 JSON') from error
        if run_id:
            self.audit.attempt_finish(
                run_id, attempt_id, status='success', http_status=response.status,
                response=data, usage=data.get('usage') or {}, ttfb_ms=first_byte_ms,
                response_headers=dict(response.headers),
            )
        return data

    async def _stream_candidate(
        self, provider: dict, model: str, messages: list[dict],
        system_prompt: str, temperature: float | None, max_tokens: int | None, run_id: str = '',
        *, inference: dict[str, str], output: _ResponseFormat | None = None,
        source_payload: dict | None = None, calls: ToolCallStream | None = None,
    ) -> AsyncGenerator[dict, None]:
        if source_payload is not None:
            # 工具续问已含系统提示、同一轮的签名、工具结果和推理参数。
            payload = {**source_payload, 'stream': True}
        else:
            payload_messages = copy.deepcopy(messages)
            if system_prompt:
                payload_messages.insert(0, {'role': 'system', 'content': system_prompt})
            payload = {
                'model': model,
                'messages': payload_messages,
                'temperature': self._config['temperature'] if temperature is None else temperature,
                'max_tokens': self._config['max_tokens'] if max_tokens is None else max_tokens,
                'stream': True,
            }
            if output:
                payload['response_format'] = output.parameter()
            apply_inference(payload, provider, self._config, inference)
        payload = _adapt_chat_payload(provider, payload)
        if run_id:
            cache_options(provider, payload, self._request_owners.get(run_id))
        input_tokens = await self._fit_tokens(provider, payload, run_id)
        api_type = provider.get('api_type', '')
        spec = provider_spec(api_type)
        flags = provider.get('capabilities', {}).get(model, {})
        if run_id and source_payload is None and flags.get('stream') is False:
            payload.pop('stream')
        elif run_id and spec.stream_usage and (provider['id'], model) not in self._no_stream_options:
            payload['stream_options'] = {'include_usage': True}
        headers = _provider_headers(provider, content_type='application/json')
        timeout = aiohttp.ClientTimeout(total=self._config['request_timeout'])

        def body_complete() -> bool:
            return bool(text_done and output and output.allow_text and not (calls and calls.calls))

        while True:
            endpoint = _provider_endpoint(provider, 'chat_path', model=model)
            if payload.get('stream'):
                endpoint = spec.protocol.stream_url(endpoint)
            headers['Accept'] = 'text/event-stream' if payload.get('stream') else 'application/json'
            wire = _provider_payload(provider, payload)
            body = json.dumps(wire, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            attempt_id = self.audit.attempt_start(
                run_id, provider, model, payload, request_bytes=len(body), endpoint=endpoint,
            ) if run_id else ''
            request_started = time.perf_counter()
            async with self._managed_post(
                provider, endpoint, headers=headers, data=body, timeout=timeout, run_id=run_id,
                model=model, operation='stream', consumer_plugin='' if run_id else 'admin',
                input_tokens=input_tokens, output_tokens=payload.get('max_tokens') or payload.get('max_completion_tokens') or 0,
            ) as response:
                if response.status < 200 or response.status >= 300:
                    raw = await response.text()
                    elapsed = round((time.perf_counter() - request_started) * 1000)
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='error', http_status=response.status,
                            response=raw, error=f'HTTP {response.status}', ttfb_ms=elapsed,
                            response_headers=dict(response.headers),
                        )
                    error = AIProviderError(f'HTTP {response.status}: {raw[:300]}')
                    if run_id and routing.unsupported(str(error), 'reasoning'):
                        self._observe(provider, model, reasoning=False)
                    if response.status in (400, 422) and 'stream_options' in payload and any(
                        key in raw.lower() for key in ('stream_options', 'include_usage')
                    ):
                        payload.pop('stream_options')
                        if self._current_provider(provider):
                            self._no_stream_options.add((provider['id'], model))
                        continue
                    if self._fallback_format(provider, payload, output, str(error)):
                        if source_payload is not None:
                            source_payload.pop('response_format', None)
                        output = None
                        continue
                    if run_id and source_payload is None and payload.get('stream') and routing.unsupported(str(error), 'stream'):
                        self._observe(provider, model, stream=False)
                        payload.pop('stream')
                        payload.pop('stream_options', None)
                        continue
                    if response.status in {400, 422} and not context_overflow(error) and repair_parameters(payload, raw):
                        continue
                    raise error

                yield {'type': 'meta', 'provider_id': provider['id'],
                       'provider_name': provider['name'], 'model': model}
                usage: dict = {}
                response_text: list[str] = []
                first_token_ms = None
                text_done = False
                output_filter = _HiddenReasoningFilter()
                observations: dict = {}
                try:
                    async for content, counts in _stream_parts(
                        response, api_type, calls, observations, body_complete=body_complete,
                    ):
                        usage = counts or usage
                        if not content or (calls and calls.calls):
                            continue
                        if first_token_ms is None:
                            first_token_ms = round((time.perf_counter() - request_started) * 1000)
                        if output:
                            content = output.feed(content)
                        if not output or output.field or output.plain:
                            content = output_filter.feed(content)
                        if content:
                            response_text.append(content)
                            yield {'type': 'delta', 'text': content}
                        if output and output.decoder.text_complete and not text_done:
                            # 正文提前闭合，调用方可先刷新正文，再继续等待其他字段和最终校验。
                            if tail := output_filter.finish():
                                response_text.append(tail)
                                yield {'type': 'delta', 'text': tail}
                            if not any(part.strip() for part in response_text):
                                raise AIProviderError('结构化输出的正文字段为空')
                            text_done = True
                            yield {'type': 'text_done'}
                    if tail := output_filter.finish():
                        response_text.append(tail)
                        yield {'type': 'delta', 'text': tail}
                    if calls and calls.calls:
                        try:
                            extra = {'_tool_message': calls.message()}
                        except ValueError as error:
                            raise AIProviderError(str(error)) from error
                    else:
                        extra = output.finish() if output else {}
                        if not response_text:
                            raise AIProviderError('stream response contained no text')
                except (Exception, asyncio.CancelledError, GeneratorExit) as error:
                    # 模型可能先报告用量，随后以截断、格式错误或中断结束。
                    if usage:
                        await self._native_usage(
                            provider, model, 'stream', self._request_owners.get(run_id, 'admin'), usage,
                            key_id=self._response_key(response),
                        )
                    if run_id:
                        self.audit.attempt_finish(
                            run_id, attempt_id, status='error', http_status=response.status,
                            usage=usage, error=str(error) or type(error).__name__,
                            ttfb_ms=first_token_ms, response_headers=dict(response.headers),
                        )
                    raise
                await self._native_usage(
                    provider, model, 'stream', self._request_owners.get(run_id, 'admin'), usage,
                    key_id=self._response_key(response),
                )
                if run_id:
                    mime = response.headers.get('Content-Type', '').lower()
                    streaming = 'event-stream' in mime or 'ndjson' in mime
                    # 部分网关仅在携带工具时退回单个 JSON，普通文本仍可流式输出。
                    with_tools = bool(payload.get('tools'))
                    self._observe(
                        provider, model, stream=streaming if streaming or not with_tools else None,
                        reasoning=observations.get('reasoning'),
                        vision=True if routing.has_image(messages) else None,
                        structured=True if 'structured' in extra else None,
                        tools=True if '_tool_message' in extra else None,
                        tool_stream=streaming if '_tool_message' in extra or (with_tools and not streaming) else None,
                    )
                    self._model_health(provider, model)
                    self.audit.attempt_finish(
                        run_id, attempt_id, status='success', http_status=response.status,
                        response={'text': ''.join(response_text), **extra}, usage=usage,
                        ttfb_ms=first_token_ms, response_headers=dict(response.headers),
                    )
            yield {'type': 'done', 'usage': usage, **extra}
            return

    async def _tool_stream_request(
        self, provider: dict, payload: dict, run_id: str, events: ToolEvents,
        text_field: str, allow_text: bool,
    ) -> dict:
        """读取一轮原生工具流；只把已完成的调用交给共用工具循环。"""
        model = payload['model']
        output = None
        if 'response_format' in payload:
            output = _ResponseFormat(payload['response_format']['json_schema']['schema'], text_field, allow_text)
        calls = ToolCallStream()
        parts: list[str] = []
        # 每一轮都可能先有工具前言。只有明确进入结构化的正文字段后才可实时投递。
        live = not payload.get('tools') or bool(output and output.field)
        async with aclosing(self._stream_candidate(
            provider, model, payload['messages'], '', None, None, run_id,
            inference={}, output=output, source_payload=payload, calls=calls,
        )) as source:
            async for event in source:
                kind = event['type']
                if kind == 'delta':
                    parts.append(event['text'])
                    if payload.get('tools') and ('response_format' not in payload or (output and output.plain)):
                        live = False
                    if live:
                        events.emit('delta', text=event['text'])
                elif kind == 'text_done' and live:
                    events.emit('text_done')
                elif kind == 'done':
                    message = event.get('_tool_message')
                    if message and events.visible:
                        raise AIExecutionIncomplete('正文开始后收到工具请求，已停止执行')
                    if not message:
                        if not live:
                            for part in parts:
                                events.emit('delta', text=part)
                        message = {'role': 'assistant', 'content': ''.join(parts)}
                    return {
                        'choices': [{'message': message}], 'usage': event.get('usage') or {},
                        '_streamed': True, **({'structured': event['structured']} if 'structured' in event else {}),
                    }
        raise AIProviderError('未收到流式工具请求的结束事件')
