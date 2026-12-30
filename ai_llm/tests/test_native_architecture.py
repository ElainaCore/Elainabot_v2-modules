"""原生能力回归测试。使用临时数据目录和本机模拟服务，不连接上游。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from ai_llm.app import native, policy
from ai_llm.app.accounting import Ledger
from ai_llm.app.native_features.catalog import NATIVE_CAPABILITIES, NATIVE_FIELDS
from ai_llm.app.service import AIService
from aiohttp import web
from aiohttp.test_utils import TestServer


class NativeArchitectureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.responses = []

        async def respond(request):
            body = None
            if request.can_read_body:
                body = await request.json() if request.content_type == 'application/json' else await request.post()
            self.requests.append((request.method, request.path, body))
            response = self.responses.pop(0)
            if isinstance(response, tuple):
                started, pending = response
                started.set()
                response = await asyncio.wait_for(pending, 5)
            return web.json_response(response) if isinstance(response, dict) else response

        folder = tempfile.TemporaryDirectory()
        self.directory = folder.name
        self.addCleanup(folder.cleanup)
        app = web.Application()
        app.router.add_route('*', '/{path:.*}', respond)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.base = str(server.make_url('/v1'))
        self.service = AIService({
            'active_provider': 'base',
            'providers': [
                {'id': 'base', 'base_url': self.base, 'model': 'chat-model'},
                {'id': 'gemini', 'api_type': 'gemini', 'base_url': str(server.make_url('/v1beta')), 'model': 'gem'},
            ],
            'native': {'tts': {'voice': 'echo'}},
            'budgets': [{'plugin': 'jobs', 'daily_tokens': 2000}],
        }, lambda _: None, folder.name)
        self.addAsyncCleanup(self.service.close)

    async def _restart(self):
        settings = self.service.config()
        await self.service.close()
        self.service = AIService(settings, lambda _: None, self.directory)
        self.addAsyncCleanup(self.service.close)

    async def _submit(self, task='job', count=1):
        self.responses.extend([{'id': 'upload'}, {'id': task, 'status': 'validating'}])
        return await self.service.batch_submit([
            {'custom_id': str(i), 'messages': [{'role': 'user', 'content': '总结'}], 'max_tokens': 100}
            for i in range(count)
        ], consumer_plugin='jobs')

    async def test_catalog_and_compatibility_entry(self):
        self.assertIsInstance(self.service, native.NativeMixin)
        self.assertEqual(tuple(NATIVE_CAPABILITIES), NATIVE_FIELDS)
        self.assertEqual(policy.NATIVE_FIELDS, NATIVE_FIELDS)
        self.assertEqual(tuple(self.service.config(section='operations')['native']), NATIVE_FIELDS)
        for operation, capability in NATIVE_CAPABILITIES.items():
            with self.subTest(operation=operation):
                route = self.service._route(operation, 'consumer', '', '')
                self.assertIsInstance(route, native._Route)
                self.assertEqual(route.endpoint, self.base + capability.openai.path)
                self.assertEqual(native._DEFAULTS[operation], (capability.openai.path, capability.openai.model))
                if capability.gemini is None:
                    with self.assertRaises(ValueError):
                        self.service._route(operation, 'consumer', 'gemini', '')
                else:
                    gem = self.service._route(operation, 'consumer', 'gemini', '')
                    self.assertEqual(gem.model, capability.gemini.model or 'gem')
                    self.assertEqual(gem.endpoint, gem.base + capability.gemini.path.format(model=gem.model))
        self.assertFalse(self.requests)

    async def test_routing_priority(self):
        await self.service.save({'native': {'file': {
            'provider_id': 'gemini', 'model': 'configured', 'path': '/custom/{model}',
        }}})
        configured = self.service._route('file', 'consumer', '', '')
        self.assertEqual(configured.endpoint, configured.base + '/custom/configured')
        self.assertTrue(configured.gemini)
        override = self.service._route('file', 'consumer', 'base', 'vendor/model')
        self.assertEqual(override.endpoint, self.base + '/custom/vendor%2Fmodel')
        self.assertEqual(override.consumer, 'consumer')

    async def test_knowledge_reuses_vectors_and_reranking(self):
        self.responses.extend([
            {'data': [{'index': 1, 'embedding': [0, 1]}, {'index': 0, 'embedding': [1, 0]}]},
            {'data': [{'index': 0, 'embedding': [1, 0]}]},
            {'results': [{'index': 1, 'relevance_score': 0.8}]},
        ])
        await self.service.rag_import('faq', ['文档一', '文档二'], consumer_plugin='writer')
        with self.assertRaises(ValueError):
            await self.service.rag_query('faq', '问题', owner='writer', consumer_plugin='reader')
        await self.service.rag_share('faq', consumer_plugin='writer')
        answer = await self.service.rag_query(
            'faq', '问题', owner='writer', consumer_plugin='reader', top_k=1, rerank=True,
        )
        self.assertEqual(answer['results'][0]['text'], '文档二')
        self.assertEqual([r[1] for r in self.requests], ['/v1/embeddings', '/v1/embeddings', '/v1/rerank'])
        self.assertEqual(self.requests[-1][2]['documents'], ['文档一', '文档二'])

    async def test_speech_search_and_file_protocols(self):
        self.responses.extend([
            {'text': '转录'},
            web.Response(body=b'audio', content_type='audio/mpeg'),
            {'output': [{'type': 'message', 'content': [{
                'type': 'output_text', 'text': '答案', 'annotations': [{'url': 'https://example.org'}],
            }]}]},
            {'candidates': [{'content': {'parts': [{'text': '摘要'}]}}]},
        ])
        transcript = await self.service.transcribe(b'voice', filename='test.wav')
        speech = await self.service.synthesize(transcript['text'])
        search = await self.service.web_search('查询')
        summary = await self.service.understand_file(b'pdf', filename='test.pdf', provider_id='gemini')
        self.assertEqual(speech['audio'], b'audio')
        self.assertEqual(self.requests[1][2]['voice'], 'echo')
        self.assertEqual(self.requests[1][2]['input'], '转录')
        self.assertEqual(search['sources'][0]['url'], 'https://example.org')
        self.assertEqual(summary['text'], '摘要')
        self.assertEqual(self.requests[3][1], '/v1beta/models/gem:generateContent')
        self.assertEqual({r['operation'] for r in self.service.usage_report()['items']}, {'asr', 'tts', 'search', 'file'})

    async def test_batch_retains_then_settles_budget_once(self):
        status = {'id': 'task-1', 'status': 'completed', 'output_file_id': 'out-1'}
        result = json.dumps({'custom_id': 'a', 'response': {'status_code': 200, 'body': {
            'choices': [{'message': {'content': '摘要'}}], 'usage': {'total_tokens': 12},
        }}}).encode()
        self.responses.extend([
            {'id': 'input-1'}, {'id': 'task-1', 'status': 'validating'},
            status, web.Response(body=result), status, web.Response(body=result),
        ])
        job = await self.service.batch_submit([{
            'custom_id': 'a', 'messages': [{'role': 'user', 'content': '总结'}], 'max_tokens': 100,
        }], consumer_plugin='jobs')
        self.assertGreater(self.service.limits('base')['keys'][0]['reserved_tokens'], 0)
        self.assertFalse(self.service.usage_report()['items'])
        with self.assertRaises(ValueError):
            await self.service.batch_status(job['id'], consumer_plugin='other')
        for _ in range(2):
            records = await self.service.batch_results(job['id'], consumer_plugin='jobs')
            self.assertEqual(records['results'][0]['text'], '摘要')
        key = self.service.limits('base')['keys'][0]
        self.assertEqual((key['reserved_tokens'], key['used_tokens']), (0, 12))
        self.assertEqual(self.requests[1][2]['input_file_id'], 'input-1')
        self.assertEqual(self.requests[-1][:2], ('GET', '/v1/files/out-1/content'))

    async def test_partial_batch_restarts_and_settles_all_files_once(self):
        await self._submit(count=5)
        reserved = self.service.limits('base')['keys'][0]['reserved_tokens']
        self.assertGreater(reserved, 0)
        status = {'id': 'job', 'status': 'expired', 'output_file_id': 'out', 'error_file_id': 'err'}
        success = b'\n'.join(json.dumps({'custom_id': str(i), 'response': {'status_code': 200, 'body': {
            'choices': [{'message': {'content': '成功'}}],
            'usage': {'prompt_tokens': 10, 'completion_tokens': 2, 'cached_tokens': 5} if i < 3 else {},
        }}}).encode() for i in range(4))
        failed = json.dumps({'custom_id': '4', 'error': {'code': 'expired'}}).encode()
        self.responses.extend([status, web.Response(body=success), web.Response(status=404)])
        with self.assertRaises(policy.AIProviderError):
            await self.service.batch_results('job', consumer_plugin='jobs')
        await self._restart()
        self.assertEqual(self.service.limits('base')['keys'][0]['reserved_tokens'], reserved)
        self.assertFalse(self.service.usage_report()['items'])
        self.assertFalse((await self.service.batch_list())['batches'][0]['settled'])
        for _ in range(2):
            self.responses.extend([status, web.Response(body=success), web.Response(body=failed)])
            answer = await self.service.batch_results('job', consumer_plugin='jobs')
            self.assertTrue(answer['settled'])
            self.assertEqual(answer['results'][0]['text'], '成功')
            self.assertEqual(answer['results'][-1]['error'], 'expired')
            self.assertEqual(self.service.limits('base')['keys'][0]['reserved_tokens'], 0)
            usage, = self.service.usage_report()['items']
            self.assertEqual((usage['requests'], usage['cache_hits'], usage['unknown_usage']), (4, 3, 1))
            self.assertEqual((usage['total_tokens'], usage['cached_tokens']), (36, 15))

    async def test_late_poll_cannot_replace_cancelled_results(self):
        await self._submit()
        started = asyncio.Event()
        pending = asyncio.get_running_loop().create_future()
        self.responses.extend([(started, pending), {'id': 'job', 'status': 'cancelled', 'output_file_id': 'out'}])
        poll = asyncio.create_task(self.service.batch_status('job', consumer_plugin='jobs'))
        await asyncio.wait_for(started.wait(), 3)
        cancelled = await self.service.batch_cancel('job', consumer_plugin='jobs')
        self.assertEqual(cancelled['status'], 'cancelled')
        pending.set_result({'id': 'job', 'status': 'in_progress'})
        self.assertEqual((await poll)['status'], 'cancelled')
        result = {'custom_id': '0', 'response': {'body': {'choices': [{'message': {'content': '部分成功'}}]}}}
        self.responses.extend([{'id': 'job', 'status': 'cancelled'}, web.Response(body=json.dumps(result).encode())])
        answer = await self.service.batch_results('job', consumer_plugin='jobs')
        self.assertEqual(answer['results'][0]['text'], '部分成功')
        self.assertTrue(answer['settled'])

    async def test_file_delayed_or_missing_complete_lines_does_not_consume_receipt(self):
        await self._submit(count=3)
        expected = self.service.limits('base')['keys'][0]['reserved_tokens']
        self.assertGreater(expected, 0)
        status = {'id': 'job', 'status': 'expired'}
        self.responses.append({**status, 'request_counts': {'total': 3, 'completed': 2}})
        with self.assertRaisesRegex(policy.AIProviderError, '尚未就绪'):
            await self.service.batch_results('job', consumer_plugin='jobs')
        await self._restart()
        output = [json.dumps({'custom_id': str(i), 'response': {'body': {
            'choices': [{'message': {'content': '完成'}}], 'usage': {'total_tokens': 10},
        }}}).encode() for i in range(2)]
        failed = json.dumps({'custom_id': '2', 'error': {'code': 'expired'}}).encode()
        for raw in (b'', output[0], output[0] + b'\n' + failed):
            self.responses.extend([{**status, 'output_file_id': 'out'}, web.Response(body=raw)])
            with self.assertRaisesRegex(policy.AIProviderError, '不完整'):
                await self.service.batch_results('job', consumer_plugin='jobs')
            self.assertEqual(self.service.limits('base')['keys'][0]['reserved_tokens'], expected)
            self.assertFalse(self.service.usage_report()['items'])
            self.assertFalse((await self.service.batch_list())['batches'][0]['settled'])
        for _ in range(2):
            self.responses.extend([status, web.Response(body=b'\n'.join(output))])
            record = await self.service.batch_results('job', consumer_plugin='jobs')
            self.assertTrue(record['settled'])
            self.assertEqual(len(record['results']), 2)
            key = self.service.limits('base')['keys'][0]
            self.assertEqual((key['used_tokens'], key['reserved_tokens']), (20, 0))

    async def test_zero_success_while_running_vs_all_failed_at_completion(self):
        await self._submit(count=2)
        self.responses.extend([
            {'id': 'job', 'status': 'in_progress', 'request_counts': {'completed': 0, 'failed': 0}},
            {'id': 'job', 'status': 'completed'},
            {'id': 'job', 'status': 'completed', 'request_counts': {'completed': 0, 'failed': 2}},
        ])
        await self.service.batch_status('job', consumer_plugin='jobs')
        with self.assertRaisesRegex(policy.AIProviderError, '尚未就绪'):
            await self.service.batch_results('job', consumer_plugin='jobs')
        self.assertGreater(self.service.limits('base')['keys'][0]['reserved_tokens'], 0)
        reply = await self.service.batch_results('job', consumer_plugin='jobs')
        self.assertTrue(reply['settled'])
        self.assertEqual(reply['results'], [])
        self.assertEqual(self.service.limits('base')['keys'][0]['reserved_tokens'], 0)
        self.assertFalse(self.service.usage_report()['items'])

    async def test_cancelled_wait_during_settlement_keeps_persisted_state_consistent(self):
        await self._submit()
        row = {'custom_id': '0', 'response': {'body': {
            'choices': [{'message': {'content': '已完成'}}], 'usage': {'total_tokens': 12},
        }}}
        self.responses.extend([{'id': 'job', 'status': 'canceled', 'output_file_id': 'out'},
                               web.Response(body=json.dumps(row).encode())])
        started = threading.Event()
        resume = threading.Event()
        finished = threading.Event()
        settle = self.service._ledger.settle_batch
        mark = native.store.mark_settled

        def delayed_settle(*args):
            started.set()
            resume.wait(4)
            settle(*args)

        def mark_and_notify(*args):
            mark(*args)
            finished.set()

        with patch.object(self.service._ledger, 'settle_batch', delayed_settle), \
                patch.object(native.store, 'mark_settled', mark_and_notify):
            task = asyncio.create_task(self.service.batch_results('job', consumer_plugin='jobs'))
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 3))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                resume.set()
            self.assertTrue(await asyncio.to_thread(finished.wait, 3))
        batch, = (await self.service.batch_list())['batches']
        self.assertEqual(batch['status'], 'cancelled')
        self.assertTrue(batch['settled'])
        key = self.service.limits('base')['keys'][0]
        self.assertEqual((key['used_tokens'], key['reserved_tokens']), (12, 0))

    async def test_failed_batch_keeps_line_and_code_without_echo(self):
        await self._submit()
        self.responses.append({'id': 'job', 'status': 'failed', 'errors': {'data': [
            {'line': 3, 'code': 'invalid_model', 'message': 'echoed private content'},
        ]}})
        reply = await self.service.batch_results('job', consumer_plugin='jobs')
        self.assertEqual(reply['results'], [])
        self.assertEqual(reply['errors'], [{'line': 3, 'code': 'invalid_model'}])
        self.assertTrue(reply['settled'])
        await self._restart()
        row, = (await self.service.batch_list())['batches']
        self.assertEqual(row['errors'], reply['errors'])
        self.assertNotIn('private content', str(row))
        self.assertNotIn('key_id', row)

    async def test_knowledge_and_batches_bind_original_path(self):
        def native_config(provider, suffix):
            return {'native': {
                'embeddings': {'provider_id': provider, 'path': '/embed-' + suffix},
                'batch': {'provider_id': provider, 'path': '/jobs-' + suffix},
            }}

        settings = self.service.config()
        settings['providers'].append({'id': 'other', 'base_url': self.base + '/b', 'model': 'b'})
        await self.service.save({**settings, **native_config('base', 'a')})
        vector = {'data': [{'embedding': [1, 0]}]}
        self.responses.append(vector)
        await self.service.rag_import('kb', ['一'], consumer_plugin='writer')
        await self._submit()
        await self.service.save(native_config('other', 'b'))
        await self._restart()
        self.responses.extend([vector, vector, {'id': 'job', 'status': 'in_progress'}, vector])
        await self.service.rag_query('kb', '一', consumer_plugin='writer')
        await self.service.rag_import('kb', ['二'], consumer_plugin='writer')
        await self.service.batch_status('job', consumer_plugin='jobs')
        await self.service.rag_import('new', ['三'], consumer_plugin='writer')
        await self._submit('job-b')
        self.assertEqual([r[1] for r in self.requests[-6:]], [
            '/v1/embed-a', '/v1/embed-a', '/v1/jobs-a/job', '/v1/b/embed-b', '/v1/b/files', '/v1/b/jobs-b',
        ])

    async def test_append_preserves_concurrent_sharing_change(self):
        vector = {'data': [{'embedding': [1, 0]}]}
        started = asyncio.Event()
        pending = asyncio.get_running_loop().create_future()
        self.responses.extend([vector, (started, pending)])
        await self.service.rag_import('kb', ['第一篇'], shared=True, consumer_plugin='writer')
        append = asyncio.create_task(self.service.rag_import('kb', ['第二篇'], shared=True, consumer_plugin='writer'))
        await asyncio.wait_for(started.wait(), 3)
        await self.service.rag_share('kb', consumer_plugin='writer', shared=False)
        pending.set_result(vector)
        self.assertFalse((await append)['shared'])
        self.assertEqual((await self.service.rag_list(consumer_plugin='reader'))['collections'], [])
        self.assertEqual((await self.service.rag_list())['collections'][0]['count'], 2)

    async def test_legacy_sqlite_paths_and_usage_are_migrated(self):
        with closing(sqlite3.connect(Path(self.directory) / 'native.sqlite3')) as db:
            db.executescript("""
                CREATE TABLE collections(owner TEXT,collection TEXT,provider_id TEXT,model TEXT,dimension INTEGER,
                    shared INTEGER,updated_at REAL, PRIMARY KEY(owner,collection));
                INSERT INTO collections VALUES ('writer','kb','base','embed',2,0,1);
                CREATE TABLE batches(consumer_plugin TEXT,id TEXT,provider_id TEXT,model TEXT,key_id TEXT,
                    status TEXT,count INTEGER,created_at INTEGER, PRIMARY KEY(consumer_plugin,id));
                INSERT INTO batches VALUES ('jobs','job','base','m','main','validating',1,1);
            """)
        with closing(sqlite3.connect(Path(self.directory) / 'usage.sqlite3')) as db:
            db.executescript("""
                CREATE TABLE daily(date TEXT,provider_id TEXT,key_id TEXT,plugin TEXT,model TEXT,operation TEXT,
                    requests INTEGER,input_tokens INTEGER,output_tokens INTEGER,cached_tokens INTEGER,
                    total_tokens INTEGER,cost REAL,unpriced INTEGER,cache_hits INTEGER,
                    PRIMARY KEY(date,provider_id,key_id,plugin,model,operation));
                INSERT INTO daily VALUES ('2020-01-01','base','main','writer','embed','embeddings',2,3,0,0,3,0,0,0);
            """)
        await self.service.save({'native': {'embeddings': {'path': '/custom'}, 'batch': {'path': '/queue'}}})
        self.responses.extend([{'data': [{'embedding': [1, 0]}]}, {'id': 'job', 'status': 'in_progress'}])
        await self.service.rag_query('kb', 'test', consumer_plugin='writer')
        await self.service.batch_status('job', consumer_plugin='jobs')
        self.assertEqual((await self.service.rag_list())['collections'][0]['path'], '/custom')
        self.assertEqual((await self.service.batch_list())['batches'][0]['path'], '/queue')
        previous, = self.service.usage_report('2020-01-01', '2020-01-01')['items']
        self.assertEqual((previous['requests'], previous['unknown_usage']), (2, 0))

    async def test_delayed_append_cannot_recreate_deleted_collection(self):
        for recreate in (False, True):
            with self.subTest(recreate=recreate):
                vector = {'data': [{'embedding': [1, 0]}]}
                started = asyncio.Event()
                pending = asyncio.get_running_loop().create_future()
                self.responses.extend([vector, (started, pending)])
                await self.service.rag_import('library', ['原记录'], consumer_plugin='owner')
                append = asyncio.create_task(self.service.rag_import('library', ['在途追加'], consumer_plugin='owner'))
                await asyncio.wait_for(started.wait(), 3)
                await self.service.rag_delete('library', consumer_plugin='owner')
                if recreate:
                    self.responses.append(vector)
                    await self.service.rag_import('library', ['新记录'], consumer_plugin='owner')
                pending.set_result(vector)
                with self.assertRaisesRegex(ValueError, '删除或重建'):
                    await append
                items = (await self.service.rag_list())['collections']
                self.assertEqual([item['count'] for item in items], [1] if recreate else [])

    async def test_asr_uses_the_validated_mime(self):
        for ext, expected in {
            'wav': 'audio/wav', 'mp3': 'audio/mpeg', 'mpga': 'audio/mpeg', 'mpeg': 'audio/mpeg',
            'm4a': 'audio/mp4', 'ogg': 'audio/ogg', 'flac': 'audio/flac', 'webm': 'audio/webm',
        }.items():
            with self.subTest(extension=ext):
                self.responses.append({'text': '转录'})
                await self.service.transcribe(b'sample', filename='clip.' + ext)
                self.assertEqual(self.requests[-1][2]['file'].content_type, expected)


class NativeBudgetTests(unittest.TestCase):
    def test_input_only_model_reserves_max_cache_rate_until_settlement(self):
        with tempfile.TemporaryDirectory() as path:
            ledger = Ledger(path)
            provider = {'id': 'p', 'model_settings': {'e': {'input_price': 1, 'cached_price': 4}}}
            args = (provider, {'id': 'main'}, 'owner', 'e', [{'daily_cost': 1, 'daily_tokens': 0}])
            token, output = ledger.reserve(*args, 200_000, 0)
            self.assertEqual(output, 0)
            self.assertEqual(ledger.pending[token]['cost'], 0.8)
            with self.assertRaises(policy.AdmissionError):
                ledger.reserve(*args, 100_000, 0)
            ledger.retain_batch(token, 'job')
            ledger.pending.clear()
            ledger = Ledger(path)
            with self.assertRaises(policy.AdmissionError):
                ledger.reserve(*args, 100_000, 0)
            ledger.settle_batch(provider, 'main', 'owner', 'e', 'job', {
                'file': [{'error': '', 'usage': {'input_tokens': 200_000, 'cached_tokens': 50_000}}],
            })
            self.assertEqual(ledger.report()[0]['cost'], 0.35)
            ledger.reserve(*args, 100_000, 0)
            with self.assertRaisesRegex(policy.AdmissionError, '单价'):
                ledger.reserve(*args, 1, 1)
