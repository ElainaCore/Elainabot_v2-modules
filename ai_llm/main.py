"""统一管理大模型服务与扩展能力。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os

import aiohttp
from aiohttp import web

from core.base.config import cfg
from core.base.logger import EXTENSION, get_logger
from core.plugin.web_pages import register_page, register_route, unregister_page, unregister_route

from .app import admin
from .app.configuration import ConfigConflictError
from .app.migration import load_ai_dev_config
from .app.service import DEFAULT_CONFIG, AIService

__module_meta__ = {
    'name': 'AI LLM 服务',
    'description': '管理模型路由、知识库、语音、工具、批处理、用量与预算',
    'version': '2.0.0',
    'author': 'ElainaBot',
}

log = get_logger(EXTENSION, 'AI LLM服务')
PREFIX = '/api/ext/ai-service'
PAGE_KEY = 'ai-service'
_instance: AIService | None = None
_ctx = None
_refresh_task: asyncio.Task | None = None
_ASSET_FILES = {
    'panel.css': 'text/css',
    'core.js': 'text/javascript',
    'providers.js': 'text/javascript',
    'app.js': 'text/javascript',
    'logs.js': 'text/javascript',
    'agent-tools.js': 'text/javascript',
    'operations.js': 'text/javascript',
    'workloads.js': 'text/javascript',
}


async def setup(ctx):
    global _instance, _ctx, _refresh_task
    _ctx = ctx
    existing = ctx.read_config()
    defaults = dict(DEFAULT_CONFIG)
    if not existing.get('providers'):
        bot_root = os.path.dirname(os.path.dirname(ctx.module_dir))
        migrated = load_ai_dev_config(
            bot_root,
            settings_get=lambda key, default: cfg.get('settings', f'ai.{key}', default),
        )
        if migrated:
            defaults = migrated
            log.info('已从 AI 开发工具迁移接口配置')
    config = ctx.ensure_config(defaults)

    def save(value):
        ctx.save_config(value)

    _instance = AIService(config, save, ctx.data_dir)
    for method, path, handler in _api_routes():
        register_route(method, PREFIX + path, handler)
    for filename in _ASSET_FILES:
        register_route('GET', f'{PREFIX}/assets/{filename}', _asset, auth=False)
    register_page(
        key=PAGE_KEY,
        label='AI LLM 服务',
        source='module',
        source_name='AI LLM 服务',
        html_file=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web', 'panel.html'),
    )
    if config.get('auto_fetch_models'):
        _queue_model_refresh()
    log.info('AI LLM 服务已启动')
    return _instance


async def teardown():
    global _instance, _ctx, _refresh_task
    if _refresh_task and not _refresh_task.done():
        _refresh_task.cancel()
    _refresh_task = None
    if _instance is not None:
        await _instance.close()
    for method, path, _handler in _api_routes():
        unregister_route(method, PREFIX + path)
    for filename in _ASSET_FILES:
        unregister_route('GET', f'{PREFIX}/assets/{filename}')
    unregister_page(PAGE_KEY)
    _instance = None
    _ctx = None


def _service() -> AIService:
    if _instance is None:
        raise web.HTTPServiceUnavailable(text='AI service is not running')
    return _instance


def get_service() -> AIService | None:
    """返回当前运行中的 AI 服务。"""
    return _instance


async def _json(request: web.Request) -> dict:
    try:
        value = await request.json()
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


async def _operations(request: web.Request):
    body = await _json(request) if request.method == 'POST' else {}
    return await admin.handle(request, _service(), body)


async def _asset(request: web.Request):
    filename = request.path.rsplit('/', 1)[-1]
    content_type = _ASSET_FILES.get(filename)
    if not content_type:
        raise web.HTTPNotFound()
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'web', filename)
    if not os.path.isfile(path):
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={
        'Cache-Control': 'no-cache',
        'Content-Type': content_type,
    })


async def _get_config(request):
    section = str(request.query.get('section') or '').strip().lower()
    return web.json_response({
        'success': True, 'data': _service().config(public=True, section=section),
    })


async def _save_config(request):
    try:
        body = await _json(request)
        section = str(request.query.get('section') or '').strip().lower()
        data = await _service().save(body, section=section, panel=True)
        if body.get('auto_fetch_models') and (not _refresh_task or _refresh_task.done()):
            _queue_model_refresh()
        return web.json_response({'success': True, 'data': data})
    except ConfigConflictError as error:
        return web.json_response({'success': False, 'error': str(error)}, status=409)
    except (TypeError, ValueError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _models(request):
    body = await _json(request)
    try:
        models = await _service().fetch_models(str(body.get('provider_id') or ''))
        return web.json_response({'success': True, 'data': {'models': models}})
    except (RuntimeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=502)


async def _balances(_request):
    return web.json_response({'success': True, 'data': await _service().provider_balances()})


def _api_routes():
    """启动和卸载使用同一份路由清单。静态资源单独注册。"""
    return [
        ('GET', '/config', _get_config),
        ('PUT', '/config', _save_config),
        ('POST', '/models', _models),
        ('GET', '/balances', _balances),
        *((method, path, _operations) for method, path in admin.ROUTES),
        *_agent_routes(),
        ('POST', '/health', _health),
        ('POST', '/capabilities', _capabilities),
        ('POST', '/refresh-all', _refresh_all),
        ('POST', '/test', _test),
        ('GET', '/runtime', _runtime),
        ('GET', '/skills', _skills),
        ('POST', '/skills', _upload_skill),
        ('DELETE', '/skills', _delete_skill),
        ('POST', '/mcp/refresh', _mcp_refresh),
        ('POST', '/interrupt', _interrupt),
        ('GET', '/logs', _logs),
        ('DELETE', '/logs', _clear_logs),
    ]


def _agent_routes():
    return [('GET', '/agent-tools', _agent_tools), ('POST', '/agent-tools', _agent_save),
            ('PUT', '/agent-tools', _agent_save), ('DELETE', '/agent-tools', _agent_delete),
            ('POST', '/agent-tools/download', _agent_download),
            ('POST', '/agent-tools/create', _agent_create), ('POST', '/agent-tools/test', _agent_test)]


async def _agent_tools(request):
    identifier = str(request.query.get('id') or '')
    try:
        store = _service().public_tools
        data = store.get(identifier) if identifier else store.status()
        return web.json_response({'success': True, 'data': data})
    except ValueError as error:
        return web.json_response({'success': False, 'error': str(error)}, status=404)


async def _agent_save(request):
    try:
        item = await asyncio.to_thread(_service().public_tools.save, await _json(request), replace=request.method == 'PUT')
        return web.json_response({'success': True, 'data': item})
    except (ValueError, TypeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _agent_delete(request):
    try:
        await asyncio.to_thread(_service().public_tools.delete, str(request.query.get('id') or ''))
        return web.json_response({'success': True, 'data': {'deleted': True}})
    except (ValueError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _agent_download(request):
    body = await _json(request)
    try:
        item = await _service().public_tools.download(url=str(body.get('url') or ''), builtin=str(body.get('builtin') or ''))
        return web.json_response({'success': True, 'data': item})
    except (ValueError, TypeError, OSError, aiohttp.ClientError, TimeoutError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _agent_create(request):
    body = await _json(request)
    try:
        item = await _service().create_public_tool(str(body.get('requirement') or ''),
            provider_id=str(body.get('provider_id') or ''), model=str(body.get('model') or ''),
            consumer_plugin=body.get('consumer_plugin', ''), tool_id=body.get('tool_id', ''),
            provider_ids=body.get('provider_ids'), models=body.get('models'))
        return web.json_response({'success': True, 'data': item})
    except (ValueError, TypeError, OSError, RuntimeError, aiohttp.ClientError, TimeoutError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _agent_test(request):
    body = await _json(request)
    try:
        result = await _service().public_tools.call(str(body.get('id') or ''), body.get('arguments', {}), allow_disabled=True)
        return web.json_response({'success': True, 'data': result})
    except (ValueError, TypeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _health(request):
    body = await _json(request)
    models = body.get('models')
    if models is not None and not isinstance(models, list):
        return web.json_response({'success': False, 'error': 'models 必须是数组'}, status=400)
    try:
        results = await _service().probe_models(
            str(body.get('provider_id') or ''), models,
            apply_results=bool(body.get('apply_results', False)),
        )
        return web.json_response({'success': True, 'data': {'results': results}})
    except (RuntimeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=502)


async def _capabilities(request):
    body = await _json(request)
    try:
        results = await _service().probe_capabilities(
            str(body.get('provider_id') or '').strip(), body.get('models'),
        )
        return web.json_response({'success': True, 'data': {'results': results}})
    except ValueError as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)
    except (RuntimeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=502)


async def _refresh_all(_request):
    result = await _refresh_models(force=True)
    return web.json_response({'success': True, 'data': result})


async def _test(request):
    body = await _json(request)
    try:
        limit = max(1, min(131072, int(body.get('max_tokens') or 200)))
    except (TypeError, ValueError, OverflowError):
        return web.json_response({'success': False, 'error': '无效的输出上限'}, status=400)
    response = web.StreamResponse(headers={
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        'Connection': 'keep-alive',
        'X-Accel-Buffering': 'no',
    })
    await response.prepare(request)
    try:
        async for event in _service().stream_complete(
            [{'role': 'user', 'content': str(body.get('message') or '你好，请简短回复。')}],
            provider_id=str(body.get('provider_id') or ''),
            model=str(body.get('model') or ''),
            max_tokens=limit,
            runtime_prompt=str(body.get('runtime_prompt') or ''),
            session_id='web:ai-service-test',
            consumer_plugin='admin', include_plugin_tools=False,
        ):
            payload = json.dumps({'success': True, 'data': event}, ensure_ascii=False)
            await response.write(f'data: {payload}\n\n'.encode())
    except (RuntimeError, OSError, aiohttp.ClientError) as error:
        payload = json.dumps({
            'success': False,
            'data': {'type': 'error', 'error': str(error)[:500]},
        }, ensure_ascii=False)
        with contextlib.suppress(ConnectionResetError, RuntimeError):
            await response.write(f'data: {payload}\n\n'.encode())
    finally:
        with contextlib.suppress(ConnectionResetError, RuntimeError):
            await response.write_eof()
    return response


async def _runtime(_request):
    return web.json_response({'success': True, 'data': _service().runtime.status()})


async def _skills(_request):
    return web.json_response({'success': True, 'data': _service().runtime.skills()})


async def _upload_skill(request):
    try:
        reader = await request.multipart()
        skill_id, filename, content = '', '', b''
        async for part in reader:
            if part.name == 'skill_id':
                skill_id = (await part.text()).strip()
            elif part.name == 'file':
                filename = part.filename or ''
                chunks = []
                size = 0
                while True:
                    chunk = await part.read_chunk(64 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > 5 * 1024 * 1024:
                        return web.json_response({
                            'success': False, 'error': 'Skill 文件不能超过 5 MB',
                        }, status=413)
                    chunks.append(chunk)
                content = b''.join(chunks)
        if not filename:
            return web.json_response({'success': False, 'error': '请选择 Skill 文件'}, status=400)
        item = _service().runtime.install_skill(filename, content, skill_id)
        return web.json_response({'success': True, 'data': item}, status=201)
    except (ValueError, RuntimeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _delete_skill(request):
    try:
        deleted = await _service().runtime.delete_skill(request.query.get('skill_id', ''))
        if not deleted:
            return web.json_response({'success': False, 'error': 'Skill 不存在'}, status=404)
        return web.json_response({'success': True, 'data': {'deleted': True}})
    except (ValueError, RuntimeError, OSError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=400)


async def _mcp_refresh(_request):
    try:
        tools = await _service().runtime.refresh_mcp_tools()
        return web.json_response({'success': True, 'data': {'tools': tools}})
    except (OSError, ValueError, RuntimeError) as error:
        return web.json_response({'success': False, 'error': str(error)}, status=502)


async def _interrupt(request):
    body = await _json(request)
    target = str(body.get('run_id') or body.get('session_id') or '').strip()
    if not target:
        return web.json_response({'success': False, 'error': '缺少 run_id 或 session_id'}, status=400)
    stopped = _service().runtime.interrupt(target)
    return web.json_response({'success': True, 'data': {'interrupted': stopped}})


async def _logs(request):
    run_id = str(request.query.get('run_id') or '').strip()
    if run_id:
        value = _service().audit.get(run_id)
        if value is None:
            return web.json_response({'success': False, 'error': '调用日志不存在'}, status=404)
        return web.json_response({'success': True, 'data': value})
    try:
        page = int(request.query.get('page') or 1)
        page_size = int(request.query.get('page_size') or 20)
    except ValueError:
        page, page_size = 1, 20
    result = _service().audit.page(
        page=page,
        page_size=page_size,
        status=str(request.query.get('status') or ''),
        provider=str(request.query.get('provider') or ''),
        search=str(request.query.get('search') or ''),
    )
    result['stats'] = _service().audit.stats()
    return web.json_response({
        'success': True,
        'data': result,
    })


async def _clear_logs(_request):
    _service().audit.clear()
    return web.json_response({'success': True, 'data': {'cleared': True}})


def _queue_model_refresh() -> None:
    global _refresh_task
    if _refresh_task is None or _refresh_task.done():
        _refresh_task = asyncio.create_task(_refresh_missing_models())


async def _refresh_models(force: bool = False) -> dict:
    service = _service()
    providers = service.config().get('providers', [])
    refreshed, failed = {}, {}
    for provider in providers:
        if not provider.get('enabled') or not (
            provider.get('api_key') or any(k.get('enabled') for k in provider.get('key_pool', []))
        ):
            continue
        if not force and len(provider.get('models', [])) > 1:
            continue
        try:
            refreshed[provider['id']] = len(await service.fetch_models(provider['id']))
        except Exception as error:
            failed[provider['id']] = str(error)[:160]
    return {'refreshed': refreshed, 'failed': failed}


async def _refresh_missing_models():
    await asyncio.sleep(1)
    try:
        result = await _refresh_models()
        if result['refreshed']:
            log.info('已自动刷新模型列表: %s', result['refreshed'])
    except asyncio.CancelledError:
        raise
    except Exception as error:
        log.warning('自动刷新模型列表失败: %s', error)
