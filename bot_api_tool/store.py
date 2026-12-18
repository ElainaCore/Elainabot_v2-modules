"""本机面板的请求预设，写操作在 SQLite 事务中完成。"""

import asyncio
import json
import sqlite3
from contextlib import closing
from uuid import uuid4


class PresetStore:
    def __init__(self, path):
        self.path = path

    def _execute(self, sql, values=(), *, fetch=False):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            cursor = conn.execute(sql, values)
            return cursor.fetchall() if fetch else cursor.rowcount

    async def start(self):
        await asyncio.to_thread(
            self._execute,
            'CREATE TABLE IF NOT EXISTS presets (id TEXT PRIMARY KEY, name TEXT NOT NULL, quick_label TEXT NOT NULL, '
            'method TEXT NOT NULL, route TEXT NOT NULL, payload TEXT NOT NULL)',
        )

    async def list(self):
        rows = await asyncio.to_thread(self._execute, 'SELECT id, name, quick_label, method, route FROM presets ORDER BY name COLLATE NOCASE, id', fetch=True)
        return [dict(zip(('id', 'name', 'quick_label', 'method', 'route'), row, strict=True)) for row in rows]

    async def get(self, preset_id):
        return await asyncio.to_thread(self._get, preset_id)

    def _get(self, preset_id):
        rows = self._execute('SELECT payload FROM presets WHERE id = ?', (preset_id,), fetch=True)
        return {'id': preset_id, **json.loads(rows[0][0])} if rows else None

    async def save(self, preset, preset_id=None):
        return await asyncio.to_thread(self._save, preset, preset_id)

    def _save(self, preset, preset_id):
        request = preset['request']
        payload = json.dumps(preset, ensure_ascii=False, separators=(',', ':'))
        fields = (preset['name'], preset['quick_label'], request['method'], request['route'], payload)
        if preset_id is None:
            preset_id = uuid4().hex
            self._execute(
                'INSERT INTO presets (name, quick_label, method, route, payload, id) VALUES (?, ?, ?, ?, ?, ?)', (*fields, preset_id)
            )
        else:
            changed = self._execute(
                'UPDATE presets SET name = ?, quick_label = ?, method = ?, route = ?, payload = ? WHERE id = ?', (*fields, preset_id)
            )
            if not changed:
                return None
        return {'id': preset_id, **preset}

    async def delete(self, preset_id):
        return bool(await asyncio.to_thread(self._execute, 'DELETE FROM presets WHERE id = ?', (preset_id,)))
