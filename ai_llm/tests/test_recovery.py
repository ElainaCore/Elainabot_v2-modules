"""回环覆盖流中断、候选切换、Token 预览与跨任务预算。"""
from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from ai_llm.app.accounting import Ledger, matches
from ai_llm.app.migration import load_ai_dev_config
from ai_llm.app.policy import AdmissionError, AIProviderError
from ai_llm.app.service import AIService
from aiohttp import web
from aiohttp.test_utils import TestServer

MESSAGES = [{'role': 'user', 'content': '测试'}]
TOOL = {'type': 'function', 'function': {'name': 'clock', 'parameters': {'type': 'object'}}}
FORMAT = {
    'response_schema': {
        'type': 'object',
        'properties': {'reply': {'type': 'string'}, 'suggestions': {'type': 'array'}},
        'required': ['reply', 'suggestions'],
    },
    'response_text_field': 'reply', 'allow_text_fallback': True,
}


def frame(text, end=None):
    chunk = {'choices': [{'delta': {'content': text}, 'finish_reason': end}]}
    return ('data: ' + json.dumps(chunk) + '\n\n').encode()


class StreamRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.mode = 'normal'
        self.models = []
        app = web.Application()
        app.router.add_post('/{endpoint:.*}', self.reply)
        server = TestServer(app, host='127.0.0.1')
        await server.start_server()
        self.addAsyncCleanup(server.close)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        providers = [
            {'id': name, 'base_url': str(server.make_url('/' + name)), 'api_key': 'test',
             'models': [name + '1', name + '2'], 'model': name + '1',
             'model_settings': {name + '1': {'context_window': 4400}, name + '2': {'context_window': 9000}}}
            for name in ('a', 'b')
        ]
        self.service = AIService({'providers': providers, 'active_provider': 'a'}, lambda _: None, tmp.name)
        self.addAsyncCleanup(self.service.close)

    async def reply(self, request):
        data = await request.json()
        model = data['model']
        self.models.append(model)
        if self.mode == 'limited' and model.startswith('a'):
            return web.Response(status=429, headers={'Retry-After': '20'})
        if self.mode == 'unavailable':
            return web.Response(status=503)
        if self.mode == 'json_length':
            return web.json_response({'choices': [{'message': {'content': '半截'}, 'finish_reason': 'length'}]})
        if not data.get('stream'):
            return web.json_response({'choices': [{'message': {'content': '完成'}}]})
        stream = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
        await stream.prepare(request)
        if self.mode == 'tool_resume' and len(self.models) == 1:
            call = {'index': 0, 'type': 'function', 'id': 'clock1', 'function': {'name': 'clock', 'arguments': '{}'}}
            event = {'choices': [{'delta': {'tool_calls': [call]}, 'finish_reason': 'tool_calls'}]}
            await stream.write(('data: ' + json.dumps(event) + '\n\ndata: [DONE]\n\n').encode())
        elif self.mode == 'tool_resume':
            await asyncio.sleep(.74)
            await stream.write(frame('工具已返回', 'stop'))
        elif self.mode == 'slow':
            await stream.write(frame('{"reply":"开头'))
            await asyncio.sleep(.74)
            await stream.write(frame('结尾","suggestions":[]}','stop'))
        elif self.mode == 'no_marker':
            await stream.write(frame('半截'))
        elif self.mode == 'malformed':
            await stream.write(frame('半截') + b'data: {bad}\n\ndata: [DONE]\n\n')
        elif self.mode == 'length':
            await stream.write(frame('半截', 'length') + b'data: [DONE]\n\n')
        elif self.mode == 'tools_truncated':
            await stream.write(frame('{"reply":"半截', 'MAX_TOKENS'))
        elif self.mode == 'no_suggestions':
            await stream.write(frame('{"reply":"完整正文","suggestions":['))
        else:
            await stream.write(frame('完成', 'stop'))
        await stream.write_eof()
        return stream

    async def test_stream_visible_restores_remaining_deadline(self):
        self.mode = 'slow'
        events = [e async for e in self.service.stream_complete(
            MESSAGES, tools=[TOOL], model_timeout=1.4, **FORMAT,
        )]
        self.assertEqual(''.join(e.get('text', '') for e in events), '开头结尾')
        self.assertEqual(events[-1]['type'], 'done')
        self.assertEqual(self.models, ['a1'])

    async def test_resumed_stream_has_remaining_deadline_without_replaying_tool(self):
        self.mode = 'tool_resume'
        handler = AsyncMock(return_value='noon')
        events = [e async for e in self.service.stream_complete(
            MESSAGES, tools=[TOOL], tool_handler=handler, model_timeout=1.4,
        )]
        handler.assert_awaited_once_with('clock', {})
        self.assertIn('tool_start', [e['type'] for e in events])
        self.assertEqual(''.join(e.get('text', '') for e in events), '工具已返回')
        self.assertEqual(events[-1]['type'], 'done')
        self.assertEqual(self.models, ['a1', 'a1'])

    async def test_visible_tool_stream_never_retries_on_max_tokens(self):
        self.mode = 'tools_truncated'
        seen = []
        with self.assertRaises(AIProviderError):
            async for event in self.service.stream_complete(MESSAGES, tools=[TOOL], max_tokens=100, **FORMAT):
                seen.append(event.get('text', ''))
        self.assertEqual(''.join(seen), '半截')
        self.assertEqual(self.models, ['a1'])

    async def test_broken_stream_never_succeeds_or_replays(self):
        for mode in ('no_marker', 'malformed', 'length', 'json_length'):
            with self.subTest(mode=mode):
                self.mode = mode
                seen = []
                self.models.clear()
                with self.assertRaises(AIProviderError):
                    async for event in self.service.stream_complete(MESSAGES):
                        seen.append(event)
                self.assertEqual([e['type'] for e in seen], ['meta', 'delta'])
                self.assertEqual(self.service.audit.get(seen[0]['run_id'])['status'], 'error')
                self.assertEqual(len(self.models), 1)

    async def test_closed_body_without_suggestions_is_delivered_once(self):
        self.mode = 'no_suggestions'
        events = [e async for e in self.service.stream_complete(MESSAGES, **FORMAT)]
        self.assertEqual(''.join(e.get('text', '') for e in events), '完整正文')
        self.assertEqual(events[-1]['type'], 'done')
        self.assertNotIn('structured', events[-1])
        self.assertEqual(self.models, ['a1'])

    async def test_retry_after_skips_remaining_models_of_same_provider(self):
        self.mode = 'limited'
        result = await self.service.complete(MESSAGES, model_timeout=3)
        self.assertEqual(result['model'], 'b1')
        self.assertEqual(self.models, ['a1', 'b1'])

    async def test_retry_after_stream(self):
        self.mode = 'limited'
        result = [event async for event in self.service.stream_complete(MESSAGES, model_timeout=3)]
        self.assertEqual(result[-1]['type'], 'done')
        self.assertEqual(self.models, ['a1', 'b1'])

    async def test_manual_selection_never_crosses_provider(self):
        self.mode = 'limited'
        with self.assertRaises(AIProviderError):
            await self.service.complete(MESSAGES, provider_id='a', model_timeout=3)
        self.assertEqual(self.models, ['a1'])

    async def test_two_remote_attempts_max(self):
        self.mode = 'unavailable'
        with self.assertRaises(AIProviderError):
            await self.service.complete(MESSAGES, model_timeout=3)
        self.assertEqual(len(self.models), 2)

    async def test_automatic_provider_still_resolves_an_explicit_model(self):
        await self.service.save({'auto_switch': False})
        result = await self.service.complete(MESSAGES, model='b1')
        self.assertEqual((result['provider_id'], result['model']), ('b', 'b1'))
        self.assertEqual(len(self.models), 1)

    async def test_count_matches_stream_route_and_runtime_prompt(self):
        await self.service.save({
            'runtime_prompt': '全局',
            'task_routes': {'chat': {'provider_id': 'a', 'model': 'a2'}},
        })
        measure = AsyncMock(return_value=(53, 'remote', True))
        with patch.object(self.service, '_measure', measure):
            result = await self.service.count_tokens(MESSAGES, stream=True, runtime_prompt='本轮', max_tokens=200)
        payload = measure.await_args.args[1]
        self.assertEqual(payload['messages'][0], {'role': 'system', 'content': '全局\n\n本轮'})
        self.assertEqual(result['context_window'], 9000)
        self.assertEqual(result['output_limit'], 200)
        events = [e async for e in self.service.stream_complete(MESSAGES, runtime_prompt='本轮', max_tokens=200)]
        self.assertEqual(events[0]['model'], result['model'])
        self.assertEqual(events[0]['provider_id'], result['provider_id'])


class MigrationTests(unittest.TestCase):
    def test_old_layouts_and_active_preset(self):
        for location in ('plugins/ai_dev', 'plugins/AI开发插件', 'modules/ai_dev', 'ai_dev'):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as root:
                data = Path(root, location, 'data')
                data.mkdir(parents=True)
                current = {'base_url': 'http://localhost/v1', 'model': 'chosen'}
                presets = {'presets': [{'id': 'alt', 'model': 'alternate'}], 'active_id': 'alt'}
                (data / 'runtime_config.json').write_text(json.dumps(current), encoding='utf8')
                (data / 'ai_presets.json').write_text(json.dumps(presets), encoding='utf8')
                result = load_ai_dev_config(root, environ={})
                self.assertEqual(result['active_provider'], 'ai-dev-alt')
                self.assertEqual({p['model'] for p in result['providers']}, {'chosen', 'alternate'})

    def test_preferences_do_not_hide_another_directory(self):
        with tempfile.TemporaryDirectory() as root:
            higher = Path(root, 'plugins/ai_dev/data')
            lower = Path(root, 'modules/ai_dev/data')
            higher.mkdir(parents=True)
            lower.mkdir(parents=True)
            (higher / 'runtime_config.json').write_text('{"temperature":0.35}', encoding='utf8')
            self.assertIsNone(load_ai_dev_config(root, environ={}))
            (lower / 'runtime_config.json').write_text('{"model":"legacy"}', encoding='utf8')
            self.assertEqual(load_ai_dev_config(root, environ={})['providers'][0]['model'], 'legacy')


class BudgetGroupingTests(unittest.TestCase):
    def test_task_group_includes_pending_and_historical_usage(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = Ledger(folder)
            provider, key = {'id': 'a'}, {'id': 'main'}
            rules = [{'plugin': 'ai_companion', 'daily_tokens': 13, 'daily_cost': 0}]
            ledger.record(provider, 'main', 'ai_companion_review', 'x', 'chat', {'total_tokens': 7})
            ledger.reserve(provider, key, 'ai_companion_background', 'y', rules, 2, 4)
            with self.assertRaises(AdmissionError):
                ledger.reserve(provider, key, 'ai_companion', 'z', rules, 1, 1)
            self.assertEqual(ledger.reserve(provider, key, 'unrelated', 'y', rules, 10, 20), ('', 20))
            usage = ledger.report()[0]
            self.assertEqual((usage['plugin_group'], usage['task']), ('ai_companion', 'review'))
            self.assertTrue(matches({'plugin': 'ai_companion_review'}, usage))
            self.assertFalse(matches({'plugin': 'ai_companion', 'task': 'main'}, usage))
            self.assertFalse(matches({'plugin': 'ai_companion'}, {'plugin': 'ai_companion_unrelated'}))

    def test_cost_group_and_task_scopes(self):
        with tempfile.TemporaryDirectory() as folder:
            ledger = Ledger(folder)
            provider = {'id': 'p', 'model_settings': {'x': {'input_price': 1_000_000, 'output_price': 1_000_000}}}
            ledger.record(provider, 'main', 'ai_companion', 'x', 'chat', {'input_tokens': 3})
            rules = [{'plugin': 'ai_companion', 'daily_tokens': 0, 'daily_cost': 10},
                     {'plugin': 'ai_companion', 'task': 'review', 'daily_tokens': 4, 'daily_cost': 0}]
            for task, expected in [('review', 3), ('reflection', 2)]:
                _, allowed = ledger.reserve(provider, {'id': 'main'}, 'ai_companion_' + task, 'x', rules, 1, 50)
                self.assertEqual(allowed, expected)
