"""本地知识分片和远端批量任务归属。每次数据库操作在工作线程独立提交。"""
from __future__ import annotations

import json
import math
import sqlite3
import struct
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

TERMINAL_STATUSES = frozenset(('completed', 'cancelled', 'failed', 'expired'))
_PHASES = {'validating': 0, 'queued': 1, 'in_progress': 2, 'finalizing': 3, 'cancelling': 4}


@contextmanager
def _db(root: str) -> Iterator[sqlite3.Connection]:
    path = Path(root) / 'native.sqlite3'
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        if db.execute('PRAGMA user_version').fetchone()[0] < 2:
            _migrate(db)
        with db:
            yield db


def _migrate(db: sqlite3.Connection) -> None:
    """旧数据保留空路径，第一次成功访问时再绑定。多个工作线程可能同时首次打开。"""
    with db:
        db.executescript('''
            BEGIN IMMEDIATE;
            CREATE TABLE IF NOT EXISTS collections (
                owner TEXT, collection TEXT, provider_id TEXT, model TEXT, dimension INTEGER,
                shared INTEGER, updated_at REAL, PRIMARY KEY(owner, collection)
            );
            CREATE TABLE IF NOT EXISTS chunks (
                owner TEXT, collection TEXT, document TEXT, part INTEGER,
                content TEXT, metadata TEXT, vector BLOB,
                PRIMARY KEY(owner,collection,document,part),
                FOREIGN KEY(owner,collection) REFERENCES collections(owner,collection) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS batches (
                consumer_plugin TEXT, id TEXT, provider_id TEXT, model TEXT, key_id TEXT,
                status TEXT, count INTEGER, created_at INTEGER, PRIMARY KEY(consumer_plugin,id)
            );
        ''')
        for table, columns in (
            ('collections', {'path': "TEXT NOT NULL DEFAULT ''", 'generation': "TEXT NOT NULL DEFAULT ''"}),
            ('batches', {
                'path': "TEXT NOT NULL DEFAULT ''", 'errors': "TEXT NOT NULL DEFAULT '[]'",
                'output_file_id': "TEXT NOT NULL DEFAULT ''", 'error_file_id': "TEXT NOT NULL DEFAULT ''",
                'settled': 'INTEGER NOT NULL DEFAULT 0',
                'completed_count': 'INTEGER NOT NULL DEFAULT -1',
            }),
        ):
            existing = {row[1] for row in db.execute(f'PRAGMA table_info({table})')}
            for name, definition in columns.items():
                if name not in existing:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN {name} {definition}')
        db.execute("UPDATE batches SET status='cancelled' WHERE status='canceled'")
        db.execute('PRAGMA user_version=2')


def _readable(db, owner: str, collection: str, consumer: str) -> dict | None:
    row = db.execute('''SELECT * FROM collections WHERE owner=? AND collection=?
                        AND (owner=? OR shared=1)''', (owner, collection, consumer)).fetchone()
    return dict(row) if row else None


def collection_info(root: str, owner: str, collection: str, consumer: str) -> dict | None:
    with _db(root) as db:
        return _readable(db, owner, collection, consumer)


def list_collections(root: str, consumer: str | None) -> list[dict]:
    with _db(root) as db:
        rows = db.execute('''
            SELECT a.owner,a.collection,a.provider_id,a.model,a.shared,a.updated_at,a.path,COUNT(DISTINCT b.document) AS count
            FROM collections a LEFT JOIN chunks b USING(owner,collection)
            WHERE ? IS NULL OR a.owner=? OR a.shared=1
            GROUP BY a.owner, a.collection ORDER BY a.updated_at DESC
        ''', (consumer, consumer))
        return [dict(row) | {'shared': bool(row['shared'])} for row in rows]


def _unit(vector: list[float]) -> list[float]:
    length = math.hypot(*vector)
    if not length or not math.isfinite(length):
        raise ValueError('知识库需要非零的有效向量')
    return [v / length for v in vector]


def put_documents(
    root: str, owner: str, collection: str, fragments: list[tuple[str, int, str, str]],
    embedding: dict, shared: bool | None, path: str = '', expected_generation: str | None = None,
) -> bool:
    dimension = embedding['dimensions']
    provider, model = embedding['provider_id'], embedding['model']
    codec = struct.Struct(f'<{dimension}f')
    with _db(root) as db:
        db.execute('BEGIN IMMEDIATE')
        old = _readable(db, owner, collection, owner)
        if expected_generation is not None and (not old or old['generation'] != expected_generation):
            raise ValueError('导入期间知识库已删除或重建，请重新确认目标集合')
        if old and (old['provider_id'], old['model'], old['dimension']) != (provider, model, dimension):
            raise ValueError('不能向同一知识库写入不同来源、模型或维度的向量')
        if old and old['path'] and old['path'] != path:
            raise ValueError('不能向同一知识库写入来自不同向量路径的文档')
        # 共享开关独立管理。追加期间的更改优先于打开导入表单时的状态。
        shared = bool(old['shared'] if old else shared)
        db.execute('''
            INSERT INTO collections(owner,collection,provider_id,model,dimension,shared,updated_at,path,generation)
            VALUES(?,?,?,?,?,?,?,?,lower(hex(randomblob(16))))
            ON CONFLICT(owner,collection) DO UPDATE SET path=excluded.path, updated_at=excluded.updated_at
        ''', (owner, collection, provider, model, dimension, shared, time.time(), path))
        db.executemany('DELETE FROM chunks WHERE owner=? AND collection=? AND document=?',
                       [(owner, collection, doc) for doc in {part[0] for part in fragments}])
        db.executemany('INSERT INTO chunks VALUES(?,?,?,?,?,?,?)', (
            (owner, collection, *part, codec.pack(*_unit(vec)))
            for part, vec in zip(fragments, embedding['embeddings'], strict=True)
        ))
        return shared


def bind_collection_path(root: str, entry: dict, path: str) -> None:
    with _db(root) as db:
        db.execute('''UPDATE collections SET path=? WHERE owner=? AND collection=? AND updated_at=? AND path='' ''',
                   (path, entry['owner'], entry['collection'], entry['updated_at']))


def retrieve(root: str, consumer: str, entry: dict, vector: list[float], limit: int) -> list[dict]:
    if len(vector) != entry['dimension']:
        raise ValueError('查询向量维度发生变化，请重新导入文档')
    query = _unit(vector)
    codec = struct.Struct(f'<{len(vector)}f')
    best: dict[str, dict] = {}
    with _db(root) as db:
        db.execute('BEGIN')
        # 网络调用期间所有者可能已撤销共享、删除或更新文档。
        if _readable(db, entry['owner'], entry['collection'], consumer) != entry:
            raise ValueError('知识库已变更，请重新查询')
        rows = db.execute('SELECT * FROM chunks WHERE owner=? AND collection=?', (entry['owner'], entry['collection']))
        for row in rows:
            doc = row['document']
            score = sum(x * y for x, y in zip(query, codec.unpack(row['vector']), strict=True))
            if doc not in best or score > best[doc]['score']:
                best[doc] = {'id': doc, 'text': row['content'], 'metadata': json.loads(row['metadata']),
                             'score': max(-1.0, min(1.0, score)), 'part': row['part']}
    return sorted(best.values(), key=lambda row: row['score'], reverse=True)[:limit]


def change_collection(
    root: str, owner: str, collection: str, *, shared: bool | None = None, ids: list[str] | None = None,
) -> int:
    with _db(root) as db:
        db.execute('BEGIN IMMEDIATE')
        scope = (owner, collection)
        if shared is not None:
            changed = db.execute('UPDATE collections SET shared=?, updated_at=? WHERE owner=? AND collection=?',
                                 (shared, time.time(), *scope))
            if not changed.rowcount:
                raise ValueError('未找到归属本插件的知识库')
            return changed.rowcount
        if ids is None:
            return db.execute('DELETE FROM collections WHERE owner=? AND collection=?', scope).rowcount
        deleted = sum(bool(db.execute('DELETE FROM chunks WHERE owner=? AND collection=? AND document=?',
                                      (*scope, doc)).rowcount) for doc in ids)
        if deleted:
            db.execute('UPDATE collections SET updated_at=? WHERE owner=? AND collection=?', (time.time(), *scope))
        return deleted


def _batch_row(row: sqlite3.Row) -> dict:
    return dict(row) | {'errors': json.loads(row['errors']), 'settled': bool(row['settled'])}


def public_batch(row: dict) -> dict:
    return {key: row[key] for key in (
        'consumer_plugin', 'id', 'provider_id', 'model', 'status', 'count', 'created_at', 'errors', 'path', 'settled',
    )}


def save_batch(root: str, row: dict) -> dict:
    """按任务串行合并远端状态。较早发出的请求可能在取消或结算之后才返回。"""
    fields = {'path': '', 'errors': [], 'output_file_id': '', 'error_file_id': '',
              'settled': False, 'completed_count': -1, **row}
    with _db(root) as db:
        db.execute('BEGIN IMMEDIATE')
        current = db.execute('SELECT * FROM batches WHERE consumer_plugin=? AND id=?',
                             (row['consumer_plugin'], row['id'])).fetchone()
        if current:
            old = _batch_row(current)
            before, after = old['status'], fields['status']
            if before != after and (before in TERMINAL_STATUSES or (
                after not in TERMINAL_STATUSES and _PHASES.get(before, 0) > _PHASES.get(after, 0)
            )):
                return old
            for key in ('provider_id', 'model', 'key_id', 'created_at', 'count', 'settled'):
                fields[key] = old[key]
            fields['path'] = old['path'] or fields['path']
            fields['completed_count'] = max(old['completed_count'], fields['completed_count'])
            for key in ('errors', 'output_file_id', 'error_file_id'):
                fields[key] = fields[key] or old[key]
        db.execute('''
            INSERT INTO batches(consumer_plugin,id,provider_id,model,key_id,status,count,created_at,path,errors,
                                output_file_id,error_file_id,settled,completed_count)
            VALUES(:consumer_plugin,:id,:provider_id,:model,:key_id,:status,:count,:created_at,:path,:errors,
                   :output_file_id,:error_file_id,:settled,:completed_count)
            ON CONFLICT(consumer_plugin,id) DO UPDATE SET status=excluded.status, path=excluded.path,
                completed_count=excluded.completed_count,
                errors=excluded.errors, output_file_id=excluded.output_file_id, error_file_id=excluded.error_file_id
        ''', fields | {'errors': json.dumps(fields['errors'])})
        return fields


def mark_settled(root: str, consumer: str, batch_id: str) -> None:
    with _db(root) as db:
        db.execute('UPDATE batches SET settled=1 WHERE consumer_plugin=? AND id=?', (consumer, batch_id))


def load_batch(root: str, consumer: str, batch_id: str) -> dict:
    with _db(root) as db:
        row = db.execute('SELECT * FROM batches WHERE consumer_plugin=? AND id=?', (consumer, batch_id)).fetchone()
        if not row:
            raise ValueError('未找到归属本插件的批处理任务')
        return _batch_row(row)


def list_batches(root: str, consumer: str | None) -> list[dict]:
    with _db(root) as db:
        return [public_batch(_batch_row(row)) for row in db.execute('''
            SELECT * FROM batches
            WHERE ? IS NULL OR consumer_plugin=? ORDER BY created_at DESC
        ''', (consumer, consumer))]
