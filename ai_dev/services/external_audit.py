"""按密钥隔离的外部接口调用记录。只收集已识别的操作和元数据。"""

import sqlite3
import threading
from contextlib import closing
from pathlib import Path

KEEP_PER_GRANT = 500


class CallLog:
    def __init__(self, directory):
        self.path = Path(directory) / "external_calls.sqlite3" if directory else None
        self.lock = threading.Lock()

    def _connect(self):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        db = sqlite3.connect(self.path, timeout=2)
        with db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, grant_id TEXT NOT NULL,
                    started REAL NOT NULL, protocol TEXT NOT NULL, client_ip TEXT,
                    operation TEXT NOT NULL, status INTEGER NOT NULL,
                    ok INTEGER NOT NULL, duration_ms INTEGER NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS key_calls ON calls(grant_id, id DESC)")
        return db

    def append(
        self, store, grant_id, started, protocol, client_ip, operation, status, ok, duration
    ):
        if not self.path:
            return
        with self.lock:
            # 删除期间仍在运行的请求不得重建已删除的日志。
            if grant_id not in store.records:
                return
            with closing(self._connect()) as db, db:
                db.execute(
                    "INSERT INTO calls (grant_id,started,protocol,client_ip,operation,status,ok,duration_ms) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    (grant_id, started, protocol, client_ip, operation, status, int(ok), duration),
                )
                db.execute(
                    "DELETE FROM calls WHERE grant_id=? AND id <= "
                    "(SELECT id FROM calls WHERE grant_id=? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                    (grant_id, grant_id, KEEP_PER_GRANT),
                )

    def page(self, grant_id, before, failures):
        if not self.path or not self.path.exists():
            return [], False
        with self.lock, closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute(
                "SELECT id,started,protocol,client_ip,operation,status,ok,duration_ms "
                "FROM calls WHERE grant_id=? AND (?=0 OR id<?) AND (?=0 OR ok=0) "
                "ORDER BY id DESC LIMIT 51",
                (grant_id, before, before, int(failures)),
            ).fetchall()
            return [{**dict(r), "ok": bool(r["ok"])} for r in rows[:50]], len(rows) > 50

    def delete(self, grant_id):
        if self.path and self.path.exists():
            with self.lock, closing(self._connect()) as db, db:
                db.execute("DELETE FROM calls WHERE grant_id=?", (grant_id,))
