"""仅供已认证的中央管理面板使用的操作。"""
from __future__ import annotations

import sqlite3

import aiohttp
from aiohttp import web

from .policy import AIProviderError


async def _knowledge(service, body):
    owner = str(body.get('owner') or 'admin').strip()
    collection = body.get('collection') or ''
    action = body.get('action')
    if action == 'import':
        return await service.rag_import(
            collection, body.get('documents'), consumer_plugin=owner, shared=body.get('shared'),
            provider_id=body.get('provider_id', ''), model=body.get('model', ''),
        )
    if action == 'query':
        return await service.rag_query(
            collection, body.get('query'), consumer_plugin=owner, top_k=int(body.get('top_k', 5)),
            rerank=bool(body.get('rerank')),
        )
    if action == 'delete':
        return await service.rag_delete(collection, consumer_plugin=owner, document_ids=body.get('document_ids'))
    if action == 'share':
        return await service.rag_share(collection, consumer_plugin=owner, shared=body.get('shared'))
    raise ValueError('未知的知识库操作')


async def _batches(service, body):
    owner = str(body.get('consumer_plugin') or 'admin').strip()
    action = body.get('action')
    if action == 'submit':
        return await service.batch_submit(
            body.get('requests'), consumer_plugin=owner, provider_id=body.get('provider_id', ''),
            model=body.get('model', ''),
        )
    handler = {'status': service.batch_status, 'results': service.batch_results, 'cancel': service.batch_cancel}.get(action)
    if handler is None:
        raise ValueError('未知的批处理操作')
    return await handler(body.get('batch_id'), consumer_plugin=owner)


ROUTES = [('GET', '/limits'), ('GET', '/usage'), ('POST', '/tokens'),
          ('GET', '/knowledge'), ('POST', '/knowledge'), ('GET', '/batches'), ('POST', '/batches')]


async def handle(request, service, body):
    name = request.path.rsplit('/', 1)[-1]
    try:
        if name == 'limits':
            data = service.limits(request.query.get('provider_id', ''))
        elif name == 'usage':
            data = service.usage_report(request.query.get('start', ''), request.query.get('end', ''))
        elif name == 'tokens':
            data = await service.count_tokens(
                body.get('messages', []), provider_id=body.get('provider_id', ''), model=body.get('model', ''),
                max_tokens=body.get('max_tokens') or 200, consumer_plugin='admin', stream=True,
                runtime_prompt=str(body.get('runtime_prompt') or ''),
            )
        elif name == 'knowledge':
            data = await service.rag_list() if request.method == 'GET' else await _knowledge(service, body)
        elif name == 'batches':
            data = await service.batch_list() if request.method == 'GET' else await _batches(service, body)
        else:
            raise web.HTTPNotFound()
        return web.json_response({'success': True, 'data': data})
    except (ValueError, TypeError, KeyError, PermissionError, LookupError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)
    except AIProviderError as error:
        return web.json_response({'success': False, 'error': str(error), 'category': error.category}, status=502)
    except (RuntimeError, OSError, aiohttp.ClientError, sqlite3.Error) as error:
        return web.json_response({'success': False, 'error': str(error) or '上游请求超时'}, status=502)
