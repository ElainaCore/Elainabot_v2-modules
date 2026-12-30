"""文档检索。向量与重排可单独调用，知识库通过同一组方法完成索引和查询。"""
from __future__ import annotations

import asyncio
import json
import math
import uuid

from .. import native_store as store
from .client import NativeClient, _Route
from .payloads import _consumer, _text


class RetrievalMixin(NativeClient):
    async def embeddings(
        self, texts: list[str] | str, *, provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        route = self._route('embeddings', consumer_plugin, provider_id, model)
        return await self._embed(texts, route)

    async def _embed(self, texts: list[str] | str, route: _Route) -> dict:
        items = [texts] if isinstance(texts, str) else texts
        if not isinstance(items, list) or not 1 <= len(items) <= 512:
            raise ValueError('每次向量化需要 1 至 512 条文本')
        items = [_text(t, '向量输入', 32_000) for t in items]
        vectors: list[list[float]] = []
        body: dict
        for start in range(0, len(items), 64):
            group = items[start:start + 64]
            if route.gemini:
                body = {'requests': [
                    {'model': f'models/{route.model}', 'content': {'parts': [{'text': text}]}} for text in group
                ]}
            else:
                body = {'model': route.model, 'input': group, 'encoding_format': 'float'}
            data, _, _ = await self._native_call(route, json=body)
            if route.gemini:
                values = [v.get('values') for v in data.get('embeddings', [])]
            else:
                rows = data.get('data') or []
                indexed = {row.get('index', i): row.get('embedding') for i, row in enumerate(rows)}
                if len(rows) != len(group) or set(indexed) != set(range(len(group))):
                    raise ValueError('向量返回的索引与输入不匹配')
                values = [indexed[i] for i in range(len(group))]
            if len(values) != len(group):
                raise ValueError('向量返回的条目数量与输入不匹配')
            for vector in values:
                if (not isinstance(vector, list) or not vector or len(vector) > 65536
                        or (vectors and len(vector) != len(vectors[0]))
                        or any(type(n) not in (int, float) or not math.isfinite(n) for n in vector)):
                    raise ValueError('向量值无效或维度不一致')
                vectors.append(vector)
        return route.result(embeddings=vectors, dimensions=len(vectors[0]))

    async def rerank(
        self, query: str, documents: list[str], *, top_n: int = 5,
        provider_id: str = '', model: str = '', consumer_plugin: str = '',
    ) -> dict:
        if not isinstance(documents, list) or not 1 <= len(documents) <= 1000 or not 1 <= top_n <= 1000:
            raise ValueError('重排需要 1 至 1000 条文本，top_n 范围为 1 至 1000')
        route = self._route('rerank', consumer_plugin, provider_id, model)
        body = {'model': route.model, 'query': _text(query, '检索词'),
                'documents': [_text(t, '候选文档') for t in documents], 'top_n': min(top_n, len(documents))}
        data, _, _ = await self._native_call(route, json=body)
        results: list[dict] = []
        seen: set[int] = set()
        for row in data.get('results') or []:
            i, score = row.get('index'), row.get('relevance_score', row.get('score'))
            if (not isinstance(i, int) or not 0 <= i < len(documents) or i in seen
                    or not isinstance(score, (int, float)) or not math.isfinite(score)):
                raise ValueError('重排返回的索引或分数无效')
            seen.add(i)
            results.append({'index': i, 'text': documents[i], 'score': score})
        if not results:
            raise ValueError('重排接口未返回结果')
        return route.result(results=sorted(results, key=lambda row: row['score'], reverse=True)[:top_n])

    async def rag_import(
        self, collection: str, documents: list[str | dict], *, consumer_plugin: str,
        provider_id: str = '', model: str = '', shared: bool | None = None,
    ) -> dict:
        owner, collection = _consumer(consumer_plugin), _text(collection, '知识库名称', 128)
        if not isinstance(documents, list) or not 1 <= len(documents) <= 256:
            raise ValueError('一次需要导入 1 至 256 份文档')
        if shared is not None and not isinstance(shared, bool):
            raise ValueError('shared 必须是布尔值')
        ids: list[str] = []
        fragments = []
        for item in documents:
            row = {'text': item} if isinstance(item, str) else item
            if not isinstance(row, dict) or not isinstance(row.get('metadata', {}), dict):
                raise ValueError('每份文档需要文本或含 text 字段的对象，metadata 须为对象')
            doc = _text(row.get('id') or uuid.uuid4().hex, '文档编号', 256)
            text = _text(row.get('text', ''), '文档')
            metadata = json.dumps(row.get('metadata', {}), ensure_ascii=False, allow_nan=False)
            if len(metadata) > 8192 or doc in ids:
                raise ValueError('文档编号重复或元数据超过 8192 字符')
            ids.append(doc)
            for i in range(0, len(text), 1800):
                part = text[i:i + 1800].strip()
                if part:
                    fragments.append((doc, i // 1800, part, metadata))
            if len(fragments) > 512:
                raise ValueError('一次最多导入 512 片文档')
        old = await asyncio.to_thread(store.collection_info, self._native_dir, owner, collection, owner)
        if old:
            if (provider_id and provider_id != old['provider_id']) or (model and model != old['model']):
                raise ValueError('已存在的知识库需沿用原向量模型')
            provider_id, model = old['provider_id'], old['model']
        route = self._route('embeddings', owner, provider_id, model, path=old['path'] if old else None)
        embedded = await self._embed([part[2] for part in fragments], route)
        shared = await asyncio.to_thread(
            store.put_documents, self._native_dir, owner, collection, fragments, embedded, shared, route.path,
            old['generation'] if old else None,
        )
        return {'collection': collection, 'owner': owner, 'count': len(ids), 'document_ids': ids,
                'chunks': len(fragments), 'shared': shared, 'provider_id': embedded['provider_id'], 'model': embedded['model']}

    async def rag_list(self, *, consumer_plugin: str | None = None) -> dict:
        consumer = None if consumer_plugin is None else _consumer(consumer_plugin)
        return {'collections': await asyncio.to_thread(store.list_collections, self._native_dir, consumer)}

    async def rag_share(self, collection: str, *, consumer_plugin: str, shared: bool = True) -> dict:
        owner, collection = _consumer(consumer_plugin), _text(collection, '知识库名称', 128)
        if not isinstance(shared, bool):
            raise ValueError('shared 必须是布尔值')
        await asyncio.to_thread(store.change_collection, self._native_dir, owner, collection, shared=shared)
        return {'collection': collection, 'owner': owner, 'shared': shared}

    async def rag_delete(
        self, collection: str, *, consumer_plugin: str, document_ids: list[str] | None = None,
    ) -> dict:
        owner, collection = _consumer(consumer_plugin), _text(collection, '知识库名称', 128)
        if document_ids is not None:
            if not isinstance(document_ids, list) or not document_ids:
                raise ValueError('删除指定文档时需要非空 ID 列表')
            document_ids = [_text(value, '文档编号', 256) for value in document_ids]
        deleted = await asyncio.to_thread(store.change_collection, self._native_dir, owner, collection, ids=document_ids)
        return {'owner': owner, 'collection': collection, 'deleted': deleted}

    async def rag_query(
        self, collection: str, query: str, *, consumer_plugin: str, owner: str = '', top_k: int = 5,
        rerank: bool = False, rerank_provider_id: str = '', rerank_model: str = '',
    ) -> dict:
        consumer = _consumer(consumer_plugin)
        scope = (self._native_dir, _consumer(owner or consumer), _text(collection, '知识库名称', 128), consumer)
        if not 1 <= top_k <= 50:
            raise ValueError('top_k 范围为 1 至 50')
        entry = await asyncio.to_thread(store.collection_info, *scope)
        if not entry:
            raise ValueError('知识库不存在或未向当前插件共享')
        route = self._route('embeddings', consumer, entry['provider_id'], entry['model'], path=entry['path'])
        vector = await self._embed(query, route)
        results = await asyncio.to_thread(store.retrieve, self._native_dir, consumer, entry, vector['embeddings'][0],
                                          top_k * 3 if rerank else top_k)
        if rerank and results:
            ranked = await self.rerank(query, [r['text'] for r in results], top_n=top_k, consumer_plugin=consumer,
                                       provider_id=rerank_provider_id, model=rerank_model)
            if await asyncio.to_thread(store.collection_info, *scope) != entry:
                raise ValueError('知识库已变更，请重新查询')
            results = [results[r['index']] | {'score': r['score']} for r in ranked['results']]
        if not entry['path']:
            await asyncio.to_thread(store.bind_collection_path, self._native_dir, entry, route.path)
        return {'owner': entry['owner'], 'collection': entry['collection'], 'results': results}
