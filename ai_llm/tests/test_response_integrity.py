"""完整响应、异常流记账和过时请求的本地 HTTP 回归测试。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from unittest.mock import AsyncMock

from ai_llm.app.policy import AIProviderError, AIServiceError
from ai_llm.app.service import AIService
from aiohttp import web
from aiohttp.test_utils import TestServer

MESSAGES = [{'role': 'user', 'content': '回答'}]
TOOL = {'type': 'function', 'function': {'name': 'clock', 'parameters': {'type': 'object'}}}
FORMAT = {
    'response_schema': {
        'type': 'object',
        'properties': {'reply': {'type': 'string'}, 'suggestions': {'type': 'array'}},
        'required': ['reply', 'suggestions'],
    },
    'response_text_field': 'reply', 'allow_text_fallback': True,
}
USAGE = {'prompt_tokens': 4, 'completion_tokens': 3, 'total_tokens': 7}


def answer(text='完成', reason='stop', **fields):
    return {'choices': [{'message': {'content': text, **fields}, 'finish_reason': reason}], 'usage': USAGE}


def sse(*events):
    return web.Response(text=''.join('data: ' + json.dumps(e) + '\n\n' for e in events),
                        content_type='text/event-stream')


class ResponseIntegrityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.incoming = []
        self.replies = []
        app = web.Application()
        app.router.add_route('*', '/{tail:.*}', self.reply)
        server = TestServer(app, host='127.0.0.1')
        await server.start_server()
        self.addAsyncCleanup(server.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = str(server.make_url('/v1'))
        self.provider = {'id': 'p', 'base_url': self.base, 'model': 'a', 'models': ['a', 'b']}
        self.service = AIService({'providers': [self.provider]}, lambda _: None, tmp.name)
        self.addAsyncCleanup(self.service.close)

    async def reply(self, request):
        self.incoming.append(await request.json() if request.method == 'POST' else request.path)
        if not self.replies:
            return web.json_response(answer())
        item = self.replies.pop(0)
        if callable(item):
            return await item()
        return item if isinstance(item, web.Response) else web.json_response(item)

    async def test_truncated_nonstream_responses(self):
        for protocol, body in [
            ('openai', answer('半截', 'length')),
            ('openai_responses', {'status': 'incomplete', 'output': [
                {'type': 'message', 'content': [{'type': 'output_text', 'text': '半截'}]}]}),
            ('gemini', {'candidates': [{'content': {'parts': [{'text': '半截'}]}, 'finishReason': 'MAX_TOKENS'}]}),
        ]:
            with self.subTest(protocol=protocol):
                await self.service.save({'providers': [{**self.provider, 'api_type': protocol}]})
                self.replies.append(body)
                with self.assertRaises(AIProviderError):
                    await self.service.complete(MESSAGES, model='a')

    async def test_nonstream_can_keep_closed_reply_on_length(self):
        self.replies.append(answer('{"reply":"完整","suggestions":[', 'length'))
        result = await self.service.complete(MESSAGES, model='a', **FORMAT)
        self.assertEqual(result['text'], '完整')
        self.assertNotIn('structured', result)
        self.assertEqual(len(self.incoming), 1)

    async def test_nonstream_rejects_partial_tool_and_duplicate_ids_before_dispatch(self):
        call = {'id': 'x', 'type': 'function', 'function': {'name': 'clock', 'arguments': '{}'}}
        handler = AsyncMock(return_value={'ok': True})
        for reason, calls in [('length', [call]), ('tool_calls', [call, call])]:
            with self.subTest(reason=reason):
                self.replies.append(answer('', reason, tool_calls=calls))
                with self.assertRaises(AIProviderError):
                    await self.service.complete(MESSAGES, tools=[TOOL], tool_handler=handler, model='a')
                handler.assert_not_awaited()

    async def test_closing_at_done_has_completed_audit_and_runtime(self):
        self.replies.append(sse({'choices': [{'delta': {'content': '完整'}, 'finish_reason': 'stop'}]}))
        stream = self.service.stream_complete(MESSAGES, session_id='s')
        async for event in stream:
            if event['type'] == 'done':
                break
        await stream.aclose()
        self.assertEqual(self.service.audit.get(event['run_id'])['status'], 'success')
        self.assertEqual(self.service.runtime._runs[event['run_id']]['status'], 'completed')
        self.assertNotIn(event['run_id'], self.service._request_owners)

    async def test_failed_stream_persists_reported_usage_only_once(self):
        self.replies.append(sse(
            {'choices': [{'delta': {'content': '半截'}, 'finish_reason': 'length'}]},
            {'choices': [], 'usage': USAGE},
        ))
        run_id = ''
        with self.assertRaises(AIProviderError):
            async for event in self.service.stream_complete(MESSAGES, model='a'):
                run_id = event['run_id']
        self.assertTrue(run_id)
        audit = self.service.audit.get(run_id)
        self.assertEqual(audit['status'], 'error')
        self.assertEqual(audit['usage'].get('total_tokens'), 7)
        self.assertEqual([(r['requests'], r['total_tokens']) for r in self.service.usage_report()['items']], [(1, 7)])
        self.assertEqual(self.service.limits('p')['active'], 0)

    async def test_bad_message_shape_allows_failover_instead_of_attribute_error(self):
        self.replies.extend([{'choices': [{'message': None}]}, answer('备用')])
        result = await self.service.complete(MESSAGES)
        self.assertEqual((result['model'], result['text']), ('b', '备用'))

    async def test_slow_fetch_cannot_apply_after_directory_path_change(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed():
            started.set()
            await release.wait()
            return web.json_response({'data': [{'id': 'old'}]})

        self.replies.append(delayed)
        task = asyncio.create_task(self.service.fetch_models('p'))
        await asyncio.wait_for(started.wait(), 2)
        try:
            await self.service.save({'providers': [{**self.provider, 'models_path': '/new-models'}]})
        finally:
            release.set()
        with self.assertRaises(AIServiceError):
            await task
        self.assertEqual(self.service._provider('p')['models'], ['a', 'b'])

    async def test_explicit_model_usable_when_active_default_is_disabled(self):
        await self.service.save({
            'auto_switch': False, 'providers': [{**self.provider, 'disabled_models': ['a']}],
        })
        self.assertTrue(self.service.available())
        self.assertEqual((await self.service.complete(MESSAGES, model='b'))['model'], 'b')
        await self.service.save({'providers': [{**self.provider, 'disabled_models': ['a', 'b']}]})
        self.assertFalse(self.service.available())

    async def test_old_pool_result_cannot_change_new_connection(self):
        pool = [{'id': 'secondary', 'api_key': 'sample-a'}]
        await self.service.save({'providers': [{**self.provider, 'key_pool': pool}]})
        old = self.service._provider('p')
        pool[0]['api_key'] = 'sample-b'
        await self.service.save({'providers': [{**self.provider, 'key_pool': pool}]})
        self.service._observe(old, 'a', stream=False)
        self.assertNotIn('a', self.service._provider('p')['capabilities'])

    async def test_model_directory_storage_error_keeps_original_catalog(self):
        self.replies.append({'data': [{'id': 'new'}]})

        def failed_save(data):
            raise OSError('write failed')

        self.service._save_callback = failed_save
        with self.assertRaises(OSError):
            await self.service.fetch_models('p')
        self.assertEqual(self.service._provider('p')['models'], ['a', 'b'])

    async def test_unrelated_settings_change_preserves_cooling_model(self):
        self.replies.extend([web.Response(status=429), answer('备用')])
        result = await self.service.complete(MESSAGES)
        self.assertEqual(result['model'], 'b')
        await self.service.save({'runtime_prompt': '修改提示词'})
        result = await self.service.complete(MESSAGES)
        self.assertEqual(result['model'], 'b')

    async def test_turn_limit_keeps_system_and_developer_messages(self):
        await self.service.save({'context': {'max_turns': 1}})
        fixed = [{'role': role, 'content': role} for role in ('system', 'developer')]
        await self.service.complete([*fixed, {'role': 'user', 'content': '过往'}, *MESSAGES])
        self.assertEqual(self.incoming[0]['messages'], [*fixed, *MESSAGES])

    async def test_compression_preserves_current_turn_and_tool_pairs(self):
        await self.service.save({'context': {'max_tokens': 250}})
        fixed = {'role': 'system', 'content': '全程要求'}
        call = {'type': 'function', 'function': {'name': 'clock', 'arguments': '{}'}}
        current = [
            *MESSAGES,
            {'role': 'assistant', 'tool_calls': [{**call, 'id': 'a'}, {**call, 'id': 'b'}]},
            {'role': 'tool', 'tool_call_id': 'a', 'content': '结果 A'},
            {'role': 'tool', 'tool_call_id': 'b', 'content': '结果 B'},
        ]
        history = [{'role': 'user', 'content': '旧消息' * 400}, {'role': 'assistant', 'content': '旧回复'}]
        await self.service.complete([fixed, *history, *current])
        sent = self.incoming[0]['messages']
        self.assertIn(fixed, sent)
        self.assertEqual(sent[-len(current):], current)
        self.assertNotIn(history[0], sent)

    async def test_mcp_refresh_never_empties_or_reverts_newer_catalog(self):
        await self.service.save({'mcp': {'enabled': True, 'servers': [{'id': 'srv', 'endpoint': self.base}]}})
        runtime = self.service.runtime
        started, release = asyncio.Event(), asyncio.Event()
        names = iter(['old', 'stale', 'new'])

        async def rpc(server, method, params):
            if method == 'tools/call':
                return {'result': params['name']}
            name = next(names)
            if name == 'stale':
                started.set()
                await release.wait()
            return {'result': {'tools': [{'name': name}]}}

        runtime._mcp_rpc = rpc
        await runtime.refresh_mcp_tools()
        slow = asyncio.create_task(runtime.refresh_mcp_tools())
        await asyncio.wait_for(started.wait(), 2)
        try:
            old = await runtime.call_tool('mcp_srv_old', {})
            await asyncio.wait_for(runtime.refresh_mcp_tools(), 2)
        finally:
            release.set()
            await slow
        self.assertEqual(old, {'ok': True, 'result': 'old'})
        self.assertEqual(await runtime.call_tool('mcp_srv_new', {}), {'ok': True, 'result': 'new'})
        self.assertEqual(runtime.status()['mcp_tools'], 1)
        self.assertIsNone(await runtime.call_tool('mcp_srv_stale', {}))
        await self.service.save({'mcp': {'enabled': False, 'servers': []}})
        self.assertEqual(runtime.status()['mcp_tools'], 0)
        self.assertIsNone(await runtime.call_tool('mcp_srv_new', {}))
