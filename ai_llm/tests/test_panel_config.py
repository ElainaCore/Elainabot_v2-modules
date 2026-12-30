"""管理面板的配置回归，不请求真实上游。"""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from ai_llm.app.configuration import ConfigConflictError, normalize_config
from ai_llm.app.service import AIService


class PanelConfigTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.saved = []
        base = {'base_url': 'http://localhost/v1', 'models': ['x', 'y'], 'disabled_models': ['y']}
        self.service = AIService({
            'providers': [
                {**base, 'id': 'a', 'name': 'A', 'api_key': 'first',
                 'key_pool': [{'id': 'other', 'api_key': 'second'}]},
                {**base, 'id': 'b', 'name': 'B'},
            ],
            'active_provider': 'a',
            'mcp': {'servers': [{'id': 'demo', 'headers': {'A': '1', 'B': '2', 'C': '3'}}]},
        }, self.saved.append, directory.name)
        self.addAsyncCleanup(self.service.close)

    def read(self, section='providers'):
        return self.service.config(public=True, section=section)

    async def save(self, changes, section='providers'):
        return await self.service.save(changes, section=section, panel=True)

    def card(self, index, **changes):
        page = self.read()
        item = {**page['providers'][index], **changes}
        key = 'provider:' + item['id']
        return {'provider': item, 'revisions': {key: page['revisions'].get(key, '')}}

    async def test_incomplete_pages_cannot_overwrite(self):
        prior = self.service.config()
        for section, changes in (
            ('overview', {'enabled': False}),
            ('overview', {**{k: v for k, v in self.read('overview').items()
                             if k not in ('runtime_status', 'metrics')}, 'max_tokens': 0}),
            ('providers', self.read('logs')),
            ('providers', self.card(0, base_url='  ')),
            ('providers', self.card(1, base_url='invalid')),
            ('providers', {'providers': [], 'revisions': {}}),
            ('providers', {'providers': [self.read()['providers'][0]], 'revisions': self.read()['revisions']}),
        ):
            with self.subTest(section=section), self.assertRaises(ValueError):
                await self.save(changes, section)
        self.assertFalse(self.saved)
        self.assertEqual(prior, self.service.config())

    async def test_provider_updates_are_independent_and_detect_conflicts(self):
        original = self.read()
        a = self.card(0, name='updated A')
        b = self.card(1, name='updated B')
        stale = self.card(0, priority=30)
        await asyncio.gather(self.save(a), self.save(b))
        self.assertEqual([p['name'] for p in self.read()['providers']], ['updated A', 'updated B'])
        with self.assertRaises(ConfigConflictError):
            await self.save(stale)
        routing = {'smart_routing': True, 'task_routes': {'review': {'provider_id': 'b', 'model': 'x'}},
                   'revisions': original['revisions']}
        await self.save(routing)
        with self.assertRaises(ConfigConflictError):
            await self.save({**routing, 'task_routes': {}})
        self.assertEqual(self.read()['task_routes'], routing['task_routes'])
        self.assertNotIn('revisions', self.saved[-1])
        self.assertNotIn('provider', self.saved[-1])

    async def test_default_model_partial_update_keeps_other_edits(self):
        page = self.read()
        update = {
            'provider': {'id': 'a', 'base_url': 'http://localhost/v1', 'model': 'x'},
            'revisions': page['revisions'],
        }
        await self.save(self.card(1, name='renamed'))
        await self.service.save(update, section='providers')
        self.assertEqual(self.service._provider('b')['name'], 'renamed')
        self.assertEqual(self.service._provider('a')['api_key'], 'first')
        self.assertEqual(self.service._provider('a')['key_pool'][0]['api_key'], 'second')
        await self.save(self.card(0, name='changed'))
        with self.assertRaises(ConfigConflictError):
            await self.service.save(update, section='providers')

    async def test_deleted_provider_cannot_be_recreated_by_stale_edit(self):
        old = self.card(0)
        await self.save({'delete_provider_id': 'a', 'revisions': old['revisions']})
        self.assertEqual(self.read()['active_provider'], 'b')
        with self.assertRaises(ConfigConflictError):
            await self.save(old)
        with self.assertRaisesRegex(ValueError, '至少'):
            await self.save({'delete_provider_id': 'b', 'revisions': self.read()['revisions']})
        new = self.card(0, id='new', name='new')
        await self.save(new)
        with self.assertRaises(ConfigConflictError):
            await self.save(new)

    async def test_invalid_legacy_config_gets_a_fully_initialized_default(self):
        cfg = normalize_config({'providers': [{'id': 'broken', 'base_url': ' '}]})
        self.assertIn('key_pool', cfg['providers'][0])
        await self.service.save(cfg)
        for _ in range(2):
            await self.save(self.card(0, name='default'))
        self.assertEqual(self.read()['providers'][0]['name'], 'default')

    async def test_primary_key_remove_is_explicit_and_pool_survives(self):
        await self.save(self.card(0, api_key=''))
        self.assertEqual(self.service._provider('a')['api_key'], 'first')
        await self.save(self.card(0, clear_api_key=True))
        await self.save(self.card(0))
        item = self.service._provider('a')
        self.assertEqual(item['api_key'], '')
        self.assertNotIn('clear_api_key', item)
        self.assertFalse(self.read()['providers'][0]['api_key_set'])
        self.assertEqual(item['key_pool'][0]['api_key'], 'second')
        self.assertEqual([k['id'] for k in self.service.limits('a')['keys']], ['other'])

    async def test_headers_replace_delete_and_preserve_by_field(self):
        page = self.read('mcp')
        page['mcp']['servers'][0]['headers'] = {'A': '********', 'B': 'edited'}
        await self.save(page, 'mcp')
        self.assertEqual(self.saved[-1]['mcp']['servers'][0]['headers'], {'A': '1', 'B': 'edited'})
        with self.assertRaises(ConfigConflictError):
            await self.save(page, 'mcp')
        page = self.read('mcp')
        page['mcp']['servers'][0]['headers'] = {}
        await self.save(page, 'mcp')
        self.assertEqual(self.saved[-1]['mcp']['servers'][0]['headers'], {})

    async def test_operation_revisions_are_independent(self):
        expected = self.read('operations')['revisions']
        await self.save({'native': {'tts': {'voice': 'test'}}, 'revisions': expected}, 'operations')
        await self.save({'budgets': [{'daily_tokens': 900}], 'revisions': expected}, 'operations')
        with self.assertRaises(ConfigConflictError):
            await self.save({'budgets': [], 'revisions': expected}, 'operations')

    async def test_probe_keeps_order_and_does_not_conflict_with_form(self):
        card = self.card(0, name='renamed')
        answer = {'choices': [{'message': {'content': 'OK'}}]}
        with patch.object(self.service, '_request', AsyncMock(return_value=answer)) as send:
            results = await self.service.probe_models('a', ['y', 'x'])
        self.assertEqual(send.await_count, 1)
        self.assertEqual([item['model'] for item in results], ['x'])
        await self.save(card)
        provider = self.service._provider('a')
        self.assertEqual(provider['disabled_models'], ['y'])
        self.assertEqual(provider['model_priority'], ['x', 'y'])
        self.assertTrue(provider['health']['x']['ok'])
