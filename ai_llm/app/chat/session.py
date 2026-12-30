"""管理一次对话请求的候选选择、工具绑定、等待预算、审计与清理。"""
from __future__ import annotations

import asyncio
import copy
import time
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing
from typing import TYPE_CHECKING, Any

import aiohttp

from .. import policy, routing
from ..inference import normalize_inference
from ..policy import AIProviderError, AIServiceError
from ..stream_tools import ToolEvents
from .client import ChatClientMixin
from .contracts import CompletionValidator, ToolHandler
from .dispatch import RequestTools, ToolGroup, plugin_group, public_group
from .turn import TurnMixin

if TYPE_CHECKING:
    from ..public_tools import PublicToolStore
    from ..tools import PluginToolRegistry


class ChatMixin(ChatClientMixin, TurnMixin):
    if TYPE_CHECKING:
        _chat_candidates: Any
        _keys_unavailable: Any
        runtime: Any
        public_tools: PublicToolStore
        tool_registry: PluginToolRegistry

    def _prepare_chat(
        self, messages: list[dict], system_prompt: str, runtime_prompt: str, *, compress: bool,
    ) -> tuple[list[dict], str]:
        if compress and self._config.get('context', {}).get('compress_enabled', True):
            prepared = self.runtime.prepare_context(messages)
        else:
            prepared = copy.deepcopy(messages)
        prompts = [self._config.get('runtime_prompt', ''), system_prompt, runtime_prompt]
        return prepared, '\n\n'.join(item.strip() for item in prompts if str(item).strip())

    def _allow_failover(
        self, run_id: str, candidates: list[tuple[dict, str]], index: int, error: Exception,
        messages: list[dict], *, started: bool, remaining: float | None, attempts: int,
    ) -> bool:
        """普通和流式调用使用相同的失败记录与切换边界。"""
        provider, model = candidates[index]
        detail = str(error) or type(error).__name__
        self.audit.fail_running_attempt(run_id, detail)
        self.audit.event(run_id, 'error', {'category': policy.classify(error), 'model': model})
        self._model_health(provider, model, error)
        if routing.unsupported(detail, 'vision') and routing.has_image(messages):
            self._observe(provider, model, vision=False)
        if started or (remaining is not None and (remaining <= 0 or attempts >= 2)):
            return False
        # 上游刚返回的 Retry-After 可能使同一接口下所有模型同时不可用。
        # 仅剔除后续候选，保留已选模型和管理员显式限定的范围。
        if self._keys_unavailable(provider) or (
            isinstance(error, policy.AdmissionError) and error.code in ('key_limit', 'queue_timeout')
        ):
            candidates[index + 1:] = [
                pair for pair in candidates[index + 1:] if pair[0]['id'] != provider['id']
            ]
        if index + 1 >= len(candidates):
            return False
        self.audit.event(run_id, 'failover', {
            'provider_id': provider['id'], 'model': model, 'error': detail,
            'next_model': candidates[index + 1][1],
        })
        return True

    async def stream_complete(
        self,
        messages: list[dict],
        *,
        system_prompt: str = '',
        provider_id: str = '',
        model: str = '',
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        session_id: str = '',
        runtime_prompt: str = '',
        prepare_context: bool = True,
        consumer_plugin: str = '',
        model_timeout: float | None = None,
        response_schema: dict | None = None,
        response_text_field: str = '',
        allow_text_fallback: bool = False,
        task_type: str = '',
        tools: list[dict] | None = None,
        tool_handler: ToolHandler | None = None,
        max_tool_rounds: int | None = None,
        tool_timeout: float = 120,
        parallel_tool_names: list[str] | None = None,
        include_plugin_tools: bool = True,
        enable_runtime_tools: bool = False,
        enable_public_tools: bool = False,
        public_tool_ids: list[str] | None = None,
        before_public_tool: Callable[[], Awaitable[None]] | None = None,
        runtime_capabilities: list[str] | None = None,
    ) -> AsyncGenerator[dict, None]:
        if not self._config['enabled']:
            raise AIServiceError('AI module is disabled')
        if tools or enable_runtime_tools or enable_public_tools or (
            include_plugin_tools and consumer_plugin and self.tool_registry.definitions(consumer_plugin)
        ):
            # 共用 complete 的工具循环、权限校验、超时、审计和故障切换边界。
            events = ToolEvents()
            call = self.complete(
                messages, system_prompt=system_prompt, provider_id=provider_id, model=model,
                temperature=temperature, max_tokens=max_tokens, reasoning_effort=reasoning_effort,
                service_tier=service_tier, session_id=session_id, runtime_prompt=runtime_prompt,
                prepare_context=prepare_context, consumer_plugin=consumer_plugin, model_timeout=model_timeout,
                response_schema=response_schema, response_text_field=response_text_field,
                allow_text_fallback=allow_text_fallback, task_type=task_type, tools=tools,
                tool_handler=tool_handler, max_tool_rounds=max_tool_rounds, tool_timeout=tool_timeout,
                parallel_tool_names=parallel_tool_names,
                include_plugin_tools=include_plugin_tools, enable_runtime_tools=enable_runtime_tools,
                enable_public_tools=enable_public_tools, public_tool_ids=public_tool_ids,
                before_public_tool=before_public_tool, runtime_capabilities=runtime_capabilities, _stream=events,
            )
            async with aclosing(events.events(call)) as tool_source:
                async for progress in tool_source:
                    yield progress
            return
        inference = normalize_inference(reasoning_effort, service_tier, inherit=True)
        remaining = max(0.0, float(model_timeout or 0)) or None
        run_id = self.runtime.begin_run(session_id)
        self._request_owners[run_id] = consumer_plugin or 'unknown'
        error_text = ''
        started_output = False
        final_text = []
        final_usage: dict = {}
        done_event = None
        self.audit.start(run_id, kind='stream', session_id=session_id, consumer_plugin=consumer_plugin, request={
            'messages': messages, 'system_prompt': system_prompt, 'runtime_prompt': runtime_prompt,
            'provider_id': provider_id, 'model': model, 'temperature': temperature,
            'max_tokens': max_tokens, 'model_timeout': remaining, 'task_type': task_type,
            'structured_output': response_schema is not None,
        })
        try:
            candidates = self._chat_candidates(
                provider_id, model, remaining, messages=messages, task_type=task_type,
                stream=True, structured=response_schema is not None, include_backups=True,
                reasoning_effort=inference['reasoning_effort'],
            )
            if not candidates:
                raise AIServiceError('no available AI provider')
            prepared_messages, combined_prompt = self._prepare_chat(
                messages, system_prompt, runtime_prompt, compress=prepare_context,
            )
            last_error = None
            attempts = 0
            for index, (provider, candidate_model) in enumerate(candidates):
                can_switch = index + 1 < len(candidates) and attempts == 0
                first_wait = min(12.0, remaining * 0.45) if remaining and can_switch else None
                try:
                    output = self._response_format(
                        provider, candidate_model, False, response_schema, response_text_field, allow_text_fallback,
                    )
                    async with aclosing(self._stream_candidate(
                        provider, candidate_model, prepared_messages, combined_prompt,
                        temperature, max_tokens,
                        run_id, inference=inference, output=output,
                    )) as source:
                        while True:
                            # 只计等待上游的时间，yield 后的 QQ 投递不占用模型预算。
                            wait = first_wait if first_wait is not None and not started_output else remaining
                            if wait is not None and wait <= 0:
                                raise TimeoutError('模型等待时间已用完')
                            start = time.monotonic()
                            try:
                                async with asyncio.timeout(wait):
                                    event = await anext(source, None)
                            except TimeoutError as exc:
                                raise TimeoutError('流式模型响应超时') from exc
                            finally:
                                elapsed = time.monotonic() - start
                                if remaining is not None:
                                    remaining -= elapsed
                                if first_wait is not None:
                                    first_wait -= elapsed
                            if event is None:
                                break
                            event['run_id'] = run_id
                            if event.get('type') == 'delta' and event.get('text'):
                                started_output = True
                                final_text.append(str(event['text']))
                            elif event.get('type') == 'done':
                                final_usage = self.audit.total_usage(run_id, event.get('usage'))
                                event['usage'] = final_usage
                                done_event = event
                                break
                            yield event
                    if done_event is None:
                        raise AIProviderError('流式请求缺少最终结果')
                    break
                except (AIProviderError, aiohttp.ClientError, TimeoutError) as error:
                    last_error = error
                    if not isinstance(error, policy.AdmissionError):
                        attempts += 1
                    if not self._allow_failover(
                        run_id, candidates, index, error, messages,
                        started=started_output, remaining=remaining, attempts=attempts,
                    ):
                        raise
            else:
                raise last_error or AIServiceError('all AI providers failed')
        except (asyncio.CancelledError, GeneratorExit):
            error_text = 'interrupted'
            self.audit.fail_running_attempt(run_id, error_text)
            raise
        except Exception as error:
            error_text = str(error) or type(error).__name__
            self.audit.fail_running_attempt(run_id, error_text)
            raise
        finally:
            self.audit.finish(
                run_id, response={'text': ''.join(final_text)}, usage=final_usage, error=error_text,
            )
            self._request_owners.pop(run_id, None)
            self.runtime.finish_run(run_id, error_text)
        # done 是最后一个可观察事件。调用方收到后可直接关闭流或启动同会话的新请求。
        if done_event is not None:
            yield done_event

    async def complete(
        self,
        messages: list[dict],
        *,
        system_prompt: str = '',
        provider_id: str = '',
        model: str = '',
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: str | None = None,
        service_tier: str | None = None,
        tools: list[dict] | None = None,
        tool_handler: ToolHandler | None = None,
        max_tool_rounds: int | None = None,
        continuous_tools: bool = False,
        on_context_compact: Callable[[dict], None] | None = None,
        session_id: str = '',
        runtime_prompt: str = '',
        enable_runtime_tools: bool = False,
        enable_public_tools: bool = False,
        public_tool_ids: list[str] | None = None,
        before_public_tool: Callable[[], Awaitable[None]] | None = None,
        consumer_plugin: str = '',
        runtime_capabilities: list[str] | None = None,
        required_tools: list[str] | None = None,
        prepare_context: bool = True,
        completion_validator: CompletionValidator | None = None,
        execute_tools: bool = True,
        include_plugin_tools: bool = True,
        tool_timeout: float = 120,
        parallel_tool_names: list[str] | None = None,
        model_timeout: float | None = None,
        response_schema: dict | None = None,
        response_text_field: str = '',
        allow_text_fallback: bool = False,
        task_type: str = '',
        _stream: ToolEvents | None = None,
    ) -> dict:
        if not self._config['enabled']:
            raise AIServiceError('AI LLM 服务未启用')
        inference = normalize_inference(reasoning_effort, service_tier, inherit=True)
        # 交互请求共享模型等待时间，工具执行仍由单独的 tool_timeout 限制。
        remaining = max(0.0, float(model_timeout or 0)) or None
        run_id = self.runtime.begin_run(session_id)
        self._request_owners[run_id] = consumer_plugin or 'unknown'
        error_text = ''
        final_result = None
        if _stream:
            _stream.run_id = run_id
        self.audit.start(run_id, kind='stream' if _stream else 'complete', session_id=session_id, consumer_plugin=consumer_plugin, request={
            'messages': messages, 'system_prompt': system_prompt, 'runtime_prompt': runtime_prompt,
            'provider_id': provider_id, 'model': model, 'temperature': temperature,
            'max_tokens': max_tokens, 'tools': tools or [], 'task_type': task_type,
            'structured_output': response_schema is not None,
            'enable_runtime_tools': enable_runtime_tools, 'runtime_capabilities': runtime_capabilities or [],
            'enable_public_tools': bool(enable_public_tools),
            'required_tools': required_tools or [],
            'prepare_context': bool(prepare_context),
            'model_timeout': remaining,
        })
        try:
            prepared_messages, combined_prompt = self._prepare_chat(
                messages, system_prompt, runtime_prompt, compress=prepare_context and not continuous_tools,
            )
            caller = ToolGroup(list(tools or []), tool_handler)
            groups = [caller]
            if consumer_plugin and include_plugin_tools:
                groups.append(plugin_group(self.tool_registry, consumer_plugin))
            if enable_runtime_tools:
                groups.append(ToolGroup(
                    await self.runtime.tools(capability_types=runtime_capabilities),
                    self.runtime.call_tool,
                ))
            candidates = self._chat_candidates(
                provider_id, model, remaining, messages=messages, task_type=task_type, stream=_stream is not None,
                tools=enable_public_tools or any(g.definitions for g in groups), structured=response_schema is not None,
                reasoning_effort=inference['reasoning_effort'], include_backups=True,
            )
            if not candidates:
                raise AIServiceError('没有可用的 AI 接口')

            def bind_tools(provider: dict, candidate_model: str) -> RequestTools:
                selected = list(groups)
                if enable_public_tools:
                    selected.append(public_group(
                        self.public_tools, public_tool_ids, provider['id'], candidate_model, before_public_tool,
                    ))
                return RequestTools(selected, audit=self.audit, run_id=run_id, stream=_stream, timeout=tool_timeout)

            active_provider, active_model = candidates[0]
            bound = bind_tools(active_provider, active_model)
            prepared_messages = await bound.prepare(prepared_messages, required_tools, execute_tools)

            async def invoke(payload: dict) -> dict:
                if _stream:
                    flags = active_provider.get('capabilities', {}).get(active_model, {})
                    can_stream = not bound.definitions or (payload.get('tools') and flags.get('tool_stream') is not False)
                    if flags.get('stream') is not False and can_stream:
                        try:
                            return await self._tool_stream_request(
                                active_provider, payload, run_id, _stream, response_text_field,
                                allow_text_fallback,
                            )
                        except AIProviderError as error:
                            if _stream.visible or not any(routing.unsupported(str(error), k) for k in ('stream', 'tools')):
                                raise
                            flag = 'tool_stream' if payload.get('tools') else 'stream'
                            self._observe(active_provider, active_model, **{flag: False})
                return await self._request(active_provider, payload, run_id)

            async def request(payload: dict) -> dict:
                nonlocal remaining
                if remaining is None:
                    return await invoke(payload)
                if remaining <= 0:
                    raise TimeoutError('模型等待时间已用完')
                # 首次请求有备选时给后者留出时间。执行过工具后不再切换。
                timeout = remaining
                if can_switch and not bound.started and not (_stream and _stream.visible):
                    timeout = min(12.0, remaining * 0.45)
                started = time.monotonic()
                full_deadline = asyncio.get_running_loop().time() + remaining
                try:
                    async with asyncio.timeout(timeout) as deadline:
                        if _stream and timeout < remaining:
                            # 正文已可见就不能切换模型，恢复整轮截止时间，不重置已用时间。
                            _stream.on_first_delta = lambda: deadline.reschedule(full_deadline)
                        return await invoke(payload)
                except TimeoutError as exc:
                    raise TimeoutError(f'模型响应超时（已等待 {time.monotonic() - started:.1f} 秒）') from exc
                finally:
                    if _stream:
                        _stream.on_first_delta = None
                    remaining -= time.monotonic() - started

            last_error = None
            attempts = 0
            for index, (provider, candidate_model) in enumerate(candidates):
                can_switch = index + 1 < len(candidates) and attempts == 0
                try:
                    active_provider, active_model = provider, candidate_model
                    if _stream:
                        _stream.emit('meta', provider_id=provider['id'], provider_name=provider['name'], model=candidate_model)
                    if index:
                        bound = bind_tools(provider, candidate_model)
                    all_tools = bound.definitions
                    output = self._response_format(
                        provider, candidate_model, bool(all_tools), response_schema, response_text_field, allow_text_fallback,
                    )
                    result = await self._complete_candidate(
                        provider, candidate_model, prepared_messages, combined_prompt,
                        temperature, max_tokens, all_tools or None,
                        bound.call if all_tools else None, max_tool_rounds,
                        run_id, completion_validator,
                        execute_tools=execute_tools, request=request, inference=inference, stream=_stream,
                        output=output,
                        continuous_tools=continuous_tools, on_context_compact=on_context_compact,
                        parallel_names=caller.names.intersection(parallel_tool_names or ()),
                    )
                    self._model_health(provider, candidate_model)
                    result['run_id'] = run_id
                    result['usage'] = self.audit.total_usage(run_id, result.get('usage'))
                    self._observe(
                        provider, candidate_model,
                        structured=True if 'structured' in result else None,
                        vision=True if routing.has_image(messages) else None,
                    )
                    final_result = result
                    return result
                except (AIProviderError, aiohttp.ClientError, TimeoutError) as error:
                    last_error = error
                    if not isinstance(error, policy.AdmissionError):
                        attempts += 1
                    if not self._allow_failover(
                        run_id, candidates, index, error, messages,
                        started=bound.started or bool(_stream and _stream.visible), remaining=remaining, attempts=attempts,
                    ):
                        raise
            raise last_error or AIServiceError('所有接口均不可用')
        except asyncio.CancelledError:
            error_text = 'interrupted'
            self.audit.fail_running_attempt(run_id, error_text)
            raise
        except Exception as error:
            error_text = str(error) or type(error).__name__
            raise
        finally:
            self.audit.finish(
                run_id, response=final_result,
                usage=(final_result or {}).get('usage') or {}, error=error_text,
            )
            self._request_owners.pop(run_id, None)
            self.runtime.finish_run(run_id, error_text)

    async def run_agent(self, messages: list[dict], **kwargs) -> dict:
        """启用中央运行能力并执行 Agent。"""
        kwargs['enable_runtime_tools'] = True
        kwargs.setdefault('enable_public_tools', True)
        return await self.complete(messages, **kwargs)
