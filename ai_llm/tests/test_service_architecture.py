"""中央服务扩展与兼容回归。所有 HTTP 请求只发给本进程的回环服务。"""
from __future__ import annotations

import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ai_llm.app import providers, routing
from ai_llm.app.chat.dispatch import RequestTools, ToolGroup
from ai_llm.app.native_features.catalog import NATIVE_CAPABILITIES
from ai_llm.app.providers.chat import ChatProtocol, StreamPart
from ai_llm.app.service import PROVIDER_TYPES, AIService, AIServiceError, normalize_config, provider_paths
from ai_llm.app.stream_tools import ToolCallStream
from aiohttp import web
from aiohttp.test_utils import TestServer

MESSAGES = [{'role': 'user', 'content': '你好'}]


def tool(name):
    return {'type': 'function', 'function': {'name': name, 'parameters': {'type': 'object', 'properties': {}}}}


def answer(text, **extra) -> dict:
    message = {'role': 'assistant', 'content': text, **extra}
    return {'choices': [{'message': message, 'finish_reason': 'stop'}]}


def events(*frames):
    body = ''.join(f'data: {json.dumps(frame)}\n\n' for frame in frames)
    return web.Response(text=body + 'data: [DONE]\n\n', content_type='text/event-stream')


class SampleProtocol(ChatProtocol):
    """一种用于验证扩展入口的测试协议。"""

    chat_path = '/demo/{model}'

    def encode(self, payload: dict) -> dict:
        return {'question': payload['messages'][-1]['content'], 'live': payload.get('stream', False)}

    def decode(self, data: dict) -> dict:
        return answer(data['answer'])

    def stream_url(self, endpoint: str) -> str:
        return endpoint + '/live'

    def event(self, data: dict, calls: ToolCallStream | None, received_text: bool) -> StreamPart:
        return StreamPart(data['piece'], {})


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.outputs = []

        async def handle(request):
            self.requests.append((request.path, await request.json()))
            return self.outputs.pop(0)

        app = web.Application()
        app.router.add_post('/{path:.*}', handle)
        server = TestServer(app, host='127.0.0.1')
        await server.start_server()
        self.addAsyncCleanup(server.close)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cfg = {'providers': [{'id': 'demo', 'model': 'tiny', 'base_url': str(server.make_url('/v1'))}]}
        self.saved = []
        self.service = AIService(cfg, self.saved.append, directory.name)
        self.addAsyncCleanup(self.service.close)

    async def test_catalog_and_default_paths(self):
        listing = self.service.config(section='providers', public=True)
        catalog = listing['provider_catalog']
        self.assertEqual(set(catalog), PROVIDER_TYPES)
        self.assertEqual(list(routing.TASKS), listing['routing_catalog']['tasks'])
        self.assertEqual(list(routing.FEATURES), listing['routing_catalog']['features'])
        for key, spec in catalog.items():
            with self.subTest(key=key):
                self.assertEqual(spec['paths'], provider_paths(key))
                raw = {'id': 'test', 'base_url': 'http://localhost', 'api_type': key}
                self.assertEqual(normalize_config({'providers': [raw]})['providers'][0]['api_type'], key)
        catalog['gemini']['paths']['chat_path'] = 'changed'
        self.assertEqual(provider_paths('gemini')['chat_path'], '/models/{model}:generateContent')
        self.assertEqual(provider_paths('openai_responses')['chat_path'], '/responses')
        self.assertEqual(provider_paths('novelai')['image_path'], '/ai/generate-image')
        native = self.service.config(section='operations', public=True)['native_catalog']
        self.assertEqual(set(native), set(NATIVE_CAPABILITIES))
        self.assertIsNone(native['batch']['gemini'])
        self.assertEqual(native['embeddings']['gemini']['path'], '/models/{model}:batchEmbedContents')
        await self.service.save(listing, section='providers')
        self.assertTrue({'provider_catalog', 'routing_catalog', 'native_catalog'}.isdisjoint(self.saved[-1]))

    async def test_protocol_extension_without_changing_chat_flow(self):
        spec = providers.ProviderSpec('测试协议', protocol=SampleProtocol())
        # 仅在这一轮测试替换默认协议，生产目录保持只读。
        with patch.object(providers, 'PROVIDERS', {**providers.PROVIDERS, 'openai_compatible': spec}):
            self.outputs.extend([web.json_response({'answer': '你好呀'}), events({'piece': '你'}, {'piece': '好'})])
            self.assertEqual((await self.service.complete(MESSAGES))['text'], '你好呀')
            chunks = [e async for e in self.service.stream_complete(MESSAGES)]
            self.assertEqual([e['text'] for e in chunks if e['type'] == 'delta'], ['你', '好'])
            self.assertEqual(chunks[-1]['type'], 'done')
            self.assertEqual(self.requests, [
                ('/v1/demo/tiny', {'question': '你好', 'live': False}),
                ('/v1/demo/tiny/live', {'question': '你好', 'live': True}),
            ])

    def test_remote_count_protocol_and_accuracy(self):
        payload = {'model': 'tiny', 'messages': MESSAGES, 'max_tokens': 20}
        chat, chat_exact = providers.count_request('openai_compatible', payload)
        responses, responses_exact = providers.count_request('openai_responses', payload)
        gemini, gemini_exact = providers.count_request('gemini', payload)
        self.assertEqual(chat, responses)
        self.assertFalse(chat_exact)
        self.assertTrue(responses_exact and gemini_exact)
        self.assertEqual(responses.path, '/responses/input_tokens')
        self.assertNotIn('max_output_tokens', responses.body)
        self.assertEqual(gemini.path, '/models/tiny:countTokens')
        self.assertEqual(gemini.body['generateContentRequest']['model'], 'models/tiny')

    async def test_failover_before_dispatch_but_never_after_a_tool(self):
        first = self.service.config()['providers'][0]
        second = {**first, 'id': 'second', 'model': 'backup', 'models': ['backup'], 'model_priority': ['backup']}
        await self.service.save({'providers': [first, second], 'auto_switch': True})
        self.outputs.extend([web.Response(status=503), web.json_response(answer('备用'))])
        self.assertEqual((await self.service.complete(MESSAGES))['model'], 'backup')
        self.assertEqual(len(self.requests), 2)
        callback = Mock(return_value={'ok': True})
        self.outputs.append(web.Response(status=503))
        with self.assertRaises(AIServiceError):
            await self.service.complete(MESSAGES, tools=[tool('a')], tool_handler=callback, required_tools=['a'])
        callback.assert_called_once()
        self.assertEqual(len(self.requests), 3)

    async def test_structured_stream_one_generation(self):
        schema = {
            'type': 'object',
            'properties': {'reply': {'type': 'string'}, 'suggestions': {
                'type': 'array', 'items': {'type': 'string'}, 'minItems': 3, 'maxItems': 3,
            }},
            'required': ['reply', 'suggestions'], 'additionalProperties': False,
        }
        self.outputs.append(events(*[
            {'choices': [{'delta': {'content': part}}]}
            for part in ('{"reply":"你', '好"', ',"suggestions":["甲","乙","丙"]}')
        ]))
        chunks = [e async for e in self.service.stream_complete(
            MESSAGES, response_schema=schema, response_text_field='reply',
        )]
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0][1]['response_format']['json_schema']['schema'], schema)
        self.assertEqual(''.join(e.get('text', '') for e in chunks), '你好')
        self.assertEqual([e['type'] for e in chunks][-2:], ['text_done', 'done'])
        self.assertEqual(chunks[-1]['structured']['suggestions'], ['甲', '乙', '丙'])

    async def test_json_fallback_keeps_valid_state_and_executes_tool_once(self):
        callback = Mock(return_value={'answer': 'ok'})
        call = {'id': 'r1', 'type': 'function', 'function': {'name': 'lookup', 'arguments': '{}'}}
        self.outputs.extend([
            web.json_response(answer('', tool_calls=[call], reasoning_content=None,
                                     encrypted_content=None, reasoning_details=[{'type': 'summary'}])),
            web.json_response(answer('完成')),
        ])
        chunks = [e async for e in self.service.stream_complete(
            MESSAGES, tools=[tool('lookup')], tool_handler=callback,
        )]
        callback.assert_called_once_with('lookup', {})
        self.assertEqual(len(self.requests), 2)
        assistant = self.requests[1][1]['messages'][-2]
        self.assertEqual(assistant['reasoning_details'], [{'type': 'summary'}])
        self.assertNotIn('reasoning_content', assistant)
        self.assertNotIn('encrypted_content', assistant)
        self.assertEqual([e['type'] for e in chunks if e['type'].startswith('tool_')], ['tool_start', 'tool_end'])
        self.assertEqual(chunks[-1]['type'], 'done')

    async def test_required_tool_and_scoped_registration(self):
        self.service.register_plugin_tools('first', [tool('read')], lambda *_: {'source': 'first'})
        self.service.register_plugin_tools('second', [tool('other')], lambda *_: {'source': 'second'})
        self.outputs.append(web.json_response(answer('完成')))
        await self.service.complete(MESSAGES, consumer_plugin='first', required_tools=['read'])
        payload = self.requests[0][1]
        self.assertEqual([t['function']['name'] for t in payload['tools']], ['read'])
        self.assertEqual(json.loads(payload['messages'][-2]['content']), {'source': 'first'})
        with self.assertRaises(AIServiceError):
            await self.service.complete(MESSAGES, consumer_plugin='second', required_tools=['read'])
        self.assertEqual(len(self.requests), 1)

    async def test_duplicate_tool_order_and_handler_match(self):
        first = Mock(return_value={'caller': True})
        second = Mock(return_value={'plugin': True})
        registry = RequestTools(
            [ToolGroup([tool('a')], first), ToolGroup([tool('a'), tool('b')], second)],
            audit=Mock(), run_id='demo', stream=None, timeout=1,
        )
        self.assertEqual(registry.definitions, [tool('a'), tool('b')])
        self.assertEqual(await registry.call('a', {}), {'caller': True})
        self.assertEqual(await registry.call('b', {}), {'plugin': True})
        self.assertFalse((await registry.call('missing', {}))['ok'])
        first.assert_called_once_with('a', {})
        second.assert_called_once_with('b', {})


class ModuleLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_route_registration_and_teardown(self):
        from ai_llm import main

        cfg = {'auto_fetch_models': False, 'providers': [{'id': 'a', 'base_url': 'http://localhost', 'model': 'demo'}]}
        with tempfile.TemporaryDirectory() as folder, patch.multiple(
            main, register_route=Mock(), unregister_route=Mock(), register_page=Mock(), unregister_page=Mock(),
        ):
            ctx = SimpleNamespace(data_dir=folder, read_config=lambda: cfg, ensure_config=lambda defaults: cfg,
                                  save_config=lambda _: None)
            try:
                service = await main.setup(ctx)
                self.assertIs(service, main.get_service())
                routes = [call.args[:2] for call in main.register_route.call_args_list]
                self.assertEqual(len(routes), len(set(routes)))
                self.assertIn(('POST', main.PREFIX + '/test'), routes)
                self.assertIn(('GET', main.PREFIX + '/config'), routes)
            finally:
                await main.teardown()
            self.assertIsNone(main.get_service())
            self.assertCountEqual(routes, [call.args[:2] for call in main.unregister_route.call_args_list])
