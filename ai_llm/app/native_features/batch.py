"""OpenAI 兼容批处理。任务上传、提交、查询、取消和取回使用同一密钥。"""
from __future__ import annotations

import asyncio
import io
import json
import re
import time

from .. import native_store as store
from ..accounting import counts, has_limit
from ..policy import AIProviderError
from .client import NativeClient, _Route
from .payloads import _MB, _consumer, _text, _upload, _usage


def _remote_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,256}', value):
        raise ValueError('批处理接口返回了无效的任务或文件 ID')
    return value


def _error_code(value, fallback: str) -> str:
    return value if isinstance(value, str) and re.fullmatch(r'[\w.-]{1,80}', value) else fallback


def _batch_errors(data: dict) -> list[dict]:
    """任务校验可能失败且不生成结果文件。仅保留可定位的行号和错误代码。"""
    errors = data.get('errors') or []
    if isinstance(errors, dict):
        errors = [errors] if 'code' in errors else errors.get('data') or []
    if not isinstance(errors, list):
        return []
    result = []
    for value in errors:
        if isinstance(value, dict):
            line = str(value.get('line') or '')
            result.append({'code': _error_code(value.get('code'), 'batch_failed'),
                           'line': int(line) if re.fullmatch(r'[0-9]{1,10}', line) else None})
    return result


def _batch_input(requests: list[dict], route: _Route) -> bytes:
    if not isinstance(requests, list) or not 1 <= len(requests) <= 10_000:
        raise ValueError('每批需要 1 至 10000 条请求')
    ids: set[str] = set()
    buffer = io.BytesIO()
    model = route.model
    reasoning = model.lower().split('/')[-1].startswith(('gpt-5', 'gpt-6', 'o1', 'o3', 'o4'))
    for i, row in enumerate(requests):
        if not isinstance(row, dict) or not isinstance(row.get('messages'), list) or not row['messages']:
            raise ValueError('批处理每一条都需要非空的 messages 列表')
        body = dict(row)
        custom_id = _text(body.pop('custom_id', str(i)), '批处理行编号', 256)
        if custom_id in ids:
            raise ValueError('同一批请求的 custom_id 不可重复')
        ids.add(custom_id)
        if body.pop('stream', False) or body.get('model', model) != model:
            raise ValueError('批处理要求同一模型且不能开启流式')
        if any(field in body for field in ('url', 'method', 'endpoint', 'body', 'stream_options')):
            raise ValueError('请直接传入 Chat Completions 请求参数')
        body['model'] = model
        if reasoning:
            body.pop('temperature', None)
        if 'max_tokens' in body and (reasoning or route.provider.get('api_type') == 'openai'):
            body.setdefault('max_completion_tokens', body.pop('max_tokens'))
        line = {'custom_id': custom_id, 'method': 'POST', 'url': '/v1/chat/completions', 'body': body}
        buffer.write(json.dumps(line, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode())
        buffer.write(b'\n')
        if buffer.tell() > 32 * _MB:
            raise ValueError('批处理输入文件超过 32 MiB')
    return buffer.getvalue()


def _batch_output(content: bytes) -> tuple[list[dict], dict]:
    results = []
    inputs = outputs = cached = total = 0
    for number, line in enumerate(content.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            response = row.get('response') or {}
            body = response.get('body') or {}
            reason = row.get('error') or body.get('error')
            text = ((body.get('choices') or [{}])[0].get('message') or {}).get('content')
            error = ''
            if reason or not 200 <= response.get('status_code', 200) < 300 or not isinstance(text, str):
                code = reason.get('code') if isinstance(reason, dict) else ''
                error = _error_code(code, 'batch_item_failed')
            usage = _usage(body)
            if not isinstance(usage, dict):
                raise ValueError
        except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
            raise ValueError(f'批处理结果文件第 {number} 行格式无效') from None
        i, o, c, t = counts(usage)
        inputs += i
        outputs += o
        cached += c
        total += t
        results.append({'custom_id': _text(row.get('custom_id'), '批处理行编号', 256),
                        'text': '' if error else text, 'error': error, 'usage': usage})
    return results, {'prompt_tokens': inputs, 'completion_tokens': outputs, 'cached_tokens': cached, 'total_tokens': total}


def _needs_output(row: dict) -> bool:
    """成功条目已产生时，迟到的文件链接和空文件都不能当成零用量结算。"""
    completed: int = row['completed_count']
    if completed >= 0:
        return completed > 0
    return row['status'] == 'completed' and not row['error_file_id'] and not row['errors']


def _completed_count(data: dict, count: int) -> int:
    """-1 表示成功数未知。处理中报零不代表终态无成功项。"""
    info = data.get('request_counts')
    if isinstance(info, dict):
        completed = str(info.get('completed'))
        if re.fullmatch(r'[0-9]{1,6}', completed):
            successes = int(completed)
            if successes or str(info.get('failed')) == str(count):
                return successes
    return -1


class BatchMixin(NativeClient):
    def _settle_batch(self, row: dict, route: _Route, files: dict[str, list[dict]]) -> None:
        # 在同一个工作线程完成记账和任务标记，避免调用方取消等待后跳过后半段。
        self._ledger.settle_batch(route.provider, row['key_id'], route.consumer, route.model, row['id'], files)
        store.mark_settled(self._native_dir, route.consumer, row['id'])

    async def _sync_batch(self, row: dict, data: dict, route: _Route) -> dict:
        status = _text(data.get('status'), '批处理状态', 64)
        row.update(
            status='cancelled' if status == 'canceled' else status, path=route.path, errors=_batch_errors(data),
            completed_count=_completed_count(data, row['count']),
            output_file_id=data.get('output_file_id') or '', error_file_id=data.get('error_file_id') or '',
        )
        stored = await asyncio.to_thread(store.save_batch, self._native_dir, row)
        if (stored['status'] in store.TERMINAL_STATUSES and not stored['settled']
                and not stored['output_file_id'] and not stored['error_file_id'] and not _needs_output(stored)):
            await asyncio.to_thread(self._settle_batch, stored, route, {})
            stored['settled'] = True
        return stored

    async def batch_submit(
        self, requests: list[dict], *, consumer_plugin: str, provider_id: str = '', model: str = '',
    ) -> dict:
        """提交上游 Chat Completions 批处理；只在本地保存任务归属，不存请求内容。"""
        route = self._route('batch', _consumer(consumer_plugin), provider_id, model)
        limited = has_limit(self._config, route.provider, route.model, route.consumer)
        if limited and isinstance(requests, list):
            requests = [
                {**row, 'max_tokens': self._config['max_tokens']}
                if isinstance(row, dict) and not row.get('max_tokens') and not row.get('max_completion_tokens')
                else row for row in requests
            ]
        content = await asyncio.to_thread(_batch_input, requests, route)
        limits = {}
        if limited:
            from ..tokens import batch_estimate
            limits = await asyncio.to_thread(batch_estimate, content, route.provider, route.model)
        upload, key, _ = await self._native_call(
            route, endpoint=route.base + '/files', data_factory=lambda: _upload(content, 'batch.jsonl', purpose='batch'),
            **limits,
        )
        body = {'input_file_id': _remote_id(upload.get('id')), 'endpoint': '/v1/chat/completions', 'completion_window': '24h'}

        def retain(data: dict, hold: str) -> None:
            self._ledger.retain_batch(hold, _remote_id(data.get('id') or ''))

        data, _, _ = await self._native_call(route, key_id=key, json=body, on_json=retain, **limits)
        row = route.result(
            id=_remote_id(data.get('id')), consumer_plugin=route.consumer, count=len(requests),
            created_at=int(data.get('created_at') or time.time()), key_id=key,
        )
        return store.public_batch(await self._sync_batch(row, data, route))

    async def batch_list(self, *, consumer_plugin: str | None = None) -> dict:
        consumer = None if consumer_plugin is None else _consumer(consumer_plugin)
        return {'batches': await asyncio.to_thread(store.list_batches, self._native_dir, consumer)}

    async def _batch_refresh(
        self, batch_id: str, consumer: str, provider_id: str, model: str, *, cancel: bool = False,
    ) -> tuple[dict, _Route]:
        row = await asyncio.to_thread(store.load_batch, self._native_dir, _consumer(consumer), _remote_id(batch_id))
        if (provider_id and provider_id != row['provider_id']) or (model and model != row['model']):
            raise ValueError('必须使用提交批处理时的接口和模型')
        route = self._route('batch', row['consumer_plugin'], row['provider_id'], row['model'], path=row['path'])
        url = f"{route.endpoint.rstrip('/')}/{batch_id}"
        data, _, _ = await self._native_call(route, key_id=row['key_id'], endpoint=url + ('/cancel' if cancel else ''),
                                              method='POST' if cancel else 'GET')
        if data.get('id') != batch_id:
            raise ValueError('上游返回了不匹配的批处理任务 ID')
        return await self._sync_batch(row, data, route), route

    async def batch_status(
        self, batch_id: str, *, consumer_plugin: str, provider_id: str = '', model: str = '',
    ) -> dict:
        row, _ = await self._batch_refresh(batch_id, consumer_plugin, provider_id, model)
        return store.public_batch(row)

    async def batch_cancel(
        self, batch_id: str, *, consumer_plugin: str, provider_id: str = '', model: str = '',
    ) -> dict:
        row, _ = await self._batch_refresh(batch_id, consumer_plugin, provider_id, model, cancel=True)
        return store.public_batch(row)

    async def batch_results(
        self, batch_id: str, *, consumer_plugin: str, provider_id: str = '', model: str = '',
    ) -> dict:
        row, route = await self._batch_refresh(batch_id, consumer_plugin, provider_id, model)
        key = row['key_id']
        results: list[dict] = []
        if row['status'] in store.TERMINAL_STATUSES:
            if not row['output_file_id'] and _needs_output(row):
                raise AIProviderError('批处理已经完成部分请求，结果文件尚未就绪，请稍后重试取回')
            files: dict[str, list[dict]] = {}
            for file_id in (row['output_file_id'], row['error_file_id']):
                if not file_id or file_id in files:
                    continue
                endpoint = f'{route.base}/files/{_remote_id(file_id)}/content'
                raw, _, _ = await self._native_call(route, endpoint=endpoint, key_id=key, method='GET',
                                                     raw=True, limit=128 * _MB)
                files[file_id], _ = await asyncio.to_thread(_batch_output, raw)
                if file_id == row['output_file_id'] and _needs_output(row):
                    # 部分兼容接口会混排结果和错误行。失败项不能抵消缺失的成功项。
                    successes = sum(not item['error'] for item in files[file_id])
                    if not files[file_id] or successes < row['completed_count']:
                        raise AIProviderError('批处理结果文件尚不完整，请稍后重试取回')
                results.extend(files[file_id])
            if len({r['custom_id'] for r in results}) != len(results):
                raise ValueError('上游批处理结果存在重复 custom_id')
            if files:
                await asyncio.to_thread(self._settle_batch, row, route, files)
                row['settled'] = True
        return {**store.public_batch(row), 'results': results}
