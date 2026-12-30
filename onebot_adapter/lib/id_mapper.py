"""openid ↔ 10 位 QQ 号映射器

使用 SQLite 持久化存储, 为每个 openid (用户/群) 生成唯一的 10 位数字 QQ 号。
已有映射直接复用, 保证幂等。
"""

from __future__ import annotations

import asyncio
import os
import random
import sqlite3
from collections import OrderedDict

from core.base.cache_budget import CacheBudget
from core.base.tasks import finish_in_thread

_CACHE_SIZE = 8192

_QQ_MIN = 1_000_000_000
_QQ_MAX = 9_999_999_999

_DDL = """
CREATE TABLE IF NOT EXISTS id_map (
    openid  TEXT    NOT NULL,
    qq_id   INTEGER NOT NULL,
    id_type TEXT    NOT NULL DEFAULT 'user',
    PRIMARY KEY (openid, id_type)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_qq_id ON id_map (qq_id);
"""


class IDMapper:
    """异步 openid ↔ qq_id 双向映射"""

    def __init__(self, db_path: str):
        self._db_path = db_path
        self._db: sqlite3.Connection | None = None
        self._lock = asyncio.Lock()
        self._cache_fwd: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._cache_rev: dict[int, tuple[str, str]] = {}
        self.budget = CacheBudget(self, _CACHE_SIZE, adaptive=True, unit_bytes=384)

    def _open_sync(self):
        os.makedirs(os.path.dirname(os.path.abspath(self._db_path)), exist_ok=True)
        db = sqlite3.connect(self._db_path, check_same_thread=False)
        try:
            db.executescript(_DDL)
        except BaseException:
            db.close()
            raise
        self._db = db

    async def open(self):
        async with self._lock:
            if self._db is None:
                await finish_in_thread(self._open_sync)

    async def close(self):
        async with self._lock:
            db, self._db = self._db, None
            self._cache_fwd.clear()
            self._cache_rev.clear()
            if db is not None:
                await finish_in_thread(db.close)

    @property
    def _connection(self) -> sqlite3.Connection:
        if self._db is None:
            raise RuntimeError('ID 映射数据库尚未打开')
        return self._db

    def _remember(self, key: tuple[str, str], qq_id: int):
        self._cache_fwd[key] = qq_id
        self._cache_rev[qq_id] = key
        if len(self._cache_fwd) > self.budget.capacity:
            oldest, evicted = self._cache_fwd.popitem(last=False)
            self.budget.evicted(oldest, alternate=evicted)
            self._cache_rev.pop(evicted, None)

    def _cache_usage(self):
        return len(self._cache_fwd)

    def _trim_cache(self, count):
        # 与读写在同一事件循环，正反向索引必须一起更新。
        for _ in range(min(count, len(self._cache_fwd) - self.budget.capacity)):
            _, evicted = self._cache_fwd.popitem(last=False)
            self._cache_rev.pop(evicted, None)

    def _lookup_or_create(self, key: tuple[str, str]) -> int:
        db = self._connection
        query = 'SELECT qq_id FROM id_map WHERE openid=? AND id_type=?'
        row = db.execute(query, key).fetchone()
        if row:
            return int(row[0])
        # 唯一性由数据库保证，缓存只包含最近使用的映射。
        with db:
            for _ in range(100):
                qq_id = random.randint(_QQ_MIN, _QQ_MAX)
                result = db.execute(
                    'INSERT OR IGNORE INTO id_map (openid, id_type, qq_id) VALUES (?, ?, ?)',
                    (*key, qq_id),
                )
                if result.rowcount:
                    return qq_id
                row = db.execute(query, key).fetchone()
                if row:
                    return int(row[0])
        raise RuntimeError(f'无法为 {key} 分配 QQ 号')

    async def to_qq(self, openid: str, id_type: str = 'user') -> int:
        if not openid:
            return 0
        key = (openid, id_type)
        cached = self._cache_fwd.get(key)
        if cached is not None:
            self.budget.hits += 1
            self._cache_fwd.move_to_end(key)
            return cached
        self.budget.miss(key)
        async with self._lock:
            if key not in self._cache_fwd:
                self._remember(key, await finish_in_thread(self._lookup_or_create, key))
            return self._cache_fwd[key]

    def _reverse(self, qq_id: int) -> tuple[str, str] | None:
        row = self._connection.execute('SELECT openid, id_type FROM id_map WHERE qq_id=?', (qq_id,)).fetchone()
        return (row[0], row[1]) if row else None

    async def to_openid(self, qq_id: int) -> tuple[str, str] | None:
        key = self._cache_rev.get(qq_id)
        if key is not None:
            self.budget.hits += 1
            self._cache_fwd.move_to_end(key)
            return key
        self.budget.miss(qq_id)
        async with self._lock:
            if qq_id not in self._cache_rev:
                key = await finish_in_thread(self._reverse, qq_id)
                if key is not None:
                    self._remember(key, qq_id)
            return self._cache_rev.get(qq_id)

    async def to_openid_by_type(self, qq_id: int, id_type: str) -> str | None:
        result = await self.to_openid(qq_id)
        return result[0] if result and result[1] == id_type else None

    def _list_ids(self, id_type: str) -> list[int]:
        return [row[0] for row in self._connection.execute('SELECT qq_id FROM id_map WHERE id_type=?', (id_type,))]

    async def list_ids(self, id_type: str) -> list[int]:
        """列表必须包含所有已持久化的映射，包括尚未访问及已淘汰的 ID。"""
        async with self._lock:
            ids: list[int] = await finish_in_thread(self._list_ids, id_type)
            return ids
