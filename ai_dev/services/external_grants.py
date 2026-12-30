"""独立的外部接入授权。持久化摘要和授权元数据，不写入明文密钥或插件源码。"""

import hashlib
import json
import os
import secrets
import tempfile
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .external_audit import CallLog


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Grant:
    grant_id: str
    label: str
    protocol: str
    hours: int
    read_only: bool
    skill_ids: list[str]
    secure_delivery: bool
    secure_only: bool
    created_at: float
    token_digest: str
    client_ip: str | None = None
    activated_at: float | None = None
    revoked_at: float | None = None
    # 旧版 HTTP 只保存换票前或换票后的一个摘要，升级不恢复已消费的密钥。
    http_key_digest: str | None = None

    @property
    def reusable_http(self):
        return self.protocol == "http" and self.http_key_digest is not None

    @property
    def expires_at(self):
        start = self.created_at if self.reusable_http else self.activated_at
        if start is not None and self.hours:
            return start + self.hours * 3600
        return None

    @property
    def state(self):
        if self.revoked_at is not None:
            return "revoked"
        if self.expires_at is not None and time.time() >= self.expires_at:
            return "expired"
        return "pending" if self.activated_at is None else "connected"

    @property
    def active(self):
        return self.state in ("pending", "connected")

    def public(self):
        data = asdict(self)
        del data["token_digest"]
        del data["http_key_digest"]
        return {
            **data,
            "reusable_http": self.reusable_http,
            "state": self.state,
            "expires_at": self.expires_at,
        }

    def revoked(self):
        return replace(
            self,
            token_digest="",
            http_key_digest="" if self.reusable_http else None,
            revoked_at=time.time(),
        )


class GrantStore:
    """仅在框架事件循环内执行查改。文件落盘成功后再发布变更。"""

    def __init__(self, data_dir=None) -> None:
        self.path = Path(data_dir) / "external_grants.json" if data_dir else None
        self.calls = CallLog(data_dir)
        self.records: dict[str, Grant] = {}
        if self.path and self.path.exists():
            for data in json.loads(self.path.read_text(encoding="utf-8")):
                record = Grant(**data)
                if record.protocol == "ws":
                    # 2.9.0 的 WS 密钥也可直接读取 HTTP 目录。仅移动原摘要，不重签或重置绑定。
                    record = replace(
                        record, protocol="http", http_key_digest=record.token_digest, token_digest=""
                    )
                self.records[record.grant_id] = record

    def commit(self, records):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    dir=self.path.parent, delete=False, mode="w", encoding="utf-8"
                ) as file:
                    temporary = Path(file.name)
                    json.dump([asdict(r) for r in records.values()], file, ensure_ascii=False)
                os.replace(temporary, self.path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
        self.records = records

    def issue(self, settings, previous=None):
        """签发 HTTP 和 WS 共用的密钥，或独立的 MCP 令牌。"""
        grant_id = previous.grant_id if previous else secrets.token_hex(12)
        prefix = {"mcp": "eadm", "http": "eadk"}[settings["protocol"]]
        key = f"{prefix}_{secrets.token_urlsafe(32)}"
        http = settings["protocol"] == "http"
        grant = Grant(
            grant_id=grant_id,
            token_digest="" if http else digest(key),
            http_key_digest=digest(key) if http else None,
            created_at=time.time(),
            **settings,
        )
        self.save(grant)
        return grant, key

    def save(self, grant):
        self.commit({**self.records, grant.grant_id: grant})

    def delete(self, grant_id):
        updated = self.records.copy()
        del updated[grant_id]
        self.commit(updated)
        self.calls.delete(grant_id)

    def revoke_all(self):
        if any(item.active for item in self.records.values()):
            self.commit(
                {
                    key: record.revoked() if record.active else record
                    for key, record in self.records.items()
                }
            )

    def authenticate(self, token, credential):
        candidate = digest(token)
        for record in self.records.values():
            if (
                credential in ("pairing", "session", "ws")
                and record.reusable_http
                and secrets.compare_digest(record.http_key_digest, candidate)
                and record.active
            ):
                return record
            if not secrets.compare_digest(record.token_digest, candidate):
                continue
            expected = (
                "mcp"
                if record.protocol == "mcp"
                else ("session" if record.client_ip else "pairing")
            )
            if expected == credential and record.active:
                return record
        return None
