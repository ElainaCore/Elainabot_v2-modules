"""外部插件交付。按授权保留一份通过试运行的源码，只发布到指定的新目录。"""

import asyncio
import base64
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path

from core.plugin.bot_scope import current_allowed_bots
from web.tools._zipsafe import extension_install_lock

from ..runtime import FRAMEWORK_ROOT
from .external_schema import BOOL, OperationError, Tool, array, choices, string, valid

DELIVERY_SKILLS = frozenset({"plugin-development", "plugin-delivery"})
_MAX_SIZE = 512 * 1024
_TARGET = re.compile(r"[a-z][a-z0-9_]{0,47}")
_DEVICE = re.compile(r"(?i:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?")
_RESERVED = {"alone", "system", "ai_dev", "ai_llm", "data", "config"}
_EXTENSIONS = {".py", ".md", ".html", ".css", ".js", ".json"}
_WORKER = Path(__file__).with_name("plugin_trial.py").resolve()


def _record(required, **optional):
    return {
        "type": "object",
        "properties": {**required, **optional},
        "required": list(required),
        "additionalProperties": False,
    }


_FILES = {
    **array(
        _record({"path": string(160, minLength=1), "content": string(_MAX_SIZE)}), 48
    ),
    "minItems": 1,
    "description": "插件相对路径与 UTF-8 全文，必须包含 main.py。最多 48 个文件，合计 512 KiB。",
}
_CASES = array(
    _record(
        {"text": string(1000, minLength=1)},
        scene=choices("private", "group"),
        as_owner=BOOL,
        expect_match=BOOL,
        reply_contains=string(500, minLength=1),
    ),
    8,
)


def _validate_name(name):
    if (
        not isinstance(name, str)
        or not _TARGET.fullmatch(name)
        or name in _RESERVED
        or _DEVICE.fullmatch(name)
    ):
        raise OperationError(
            "请指定新插件目录名，用小写字母开头，最多 48 位小写字母、数字或下划线，不能使用保留名称"
        )


def _sources(files):
    sources = {}
    seen = set()
    size = 0
    for item in files:
        path = item["path"]
        parts = path.split("/")
        key = path.lower()
        if (
            len(parts) > 6
            or any(
                not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,79}", part)
                or part.endswith(".")
                or _DEVICE.fullmatch(part)
                or part.lower() in {"data", "config", "__pycache__"}
                for part in parts
            )
            or Path(path).suffix not in _EXTENSIONS
            or key in {"index.py", "app.py"}
            or key in seen
            or any(p.startswith(key + "/") or key.startswith(p + "/") for p in seen)
        ):
            raise OperationError(f"无效、重复或冲突的插件文件路径 {path!r}")
        seen.add(key)
        try:
            content = item["content"].encode("utf-8")
        except UnicodeError:
            raise OperationError(f"{path} 需要 UTF-8 文本") from None
        size += len(content)
        if size > _MAX_SIZE:
            raise OperationError("插件内容超过 512 KiB", 413)
        sources[path] = content
    if not sources.get("main.py", b"").strip():
        raise OperationError("请提供非空 main.py 作为插件唯一入口")
    return sources


def _manifest(sources):
    digest = hashlib.sha256()
    for path, content in sorted(sources.items()):
        digest.update(path.encode("ascii") + b"\0" + hashlib.sha256(content).digest())
    return {
        "revision": digest.hexdigest(),
        "files": sorted(sources),
        "bytes": sum(map(len, sources.values())),
    }


async def check_plugin(files):
    sources = await asyncio.to_thread(_sources, files)
    result = await asyncio.to_thread(_trial, "check", sources, None)
    if result.get("passed") is not True:
        raise OperationError(result["errors"][0])
    return {"syntax_ok": True, **_manifest(sources)}


_ARCHIVE = string(
    4 * ((_MAX_SIZE + 2) // 3),
    minLength=4,
    description="原始 ZIP 字节的标准 Base64，不带 data: 前缀。压缩前后均不超过 512 KiB。",
)


def _zip_files(archive_base64):
    """按成员限量读取，不把归档路径或属性直接交给文件系统。"""
    try:
        raw = base64.b64decode(archive_base64, validate=True)
        if len(raw) > _MAX_SIZE:
            raise OperationError("ZIP 超过 512 KiB", 413)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 96 or sum(e.file_size for e in entries) > _MAX_SIZE:
                raise OperationError("ZIP 条目过多或解压后超过 512 KiB", 413)
            members = []
            for e in entries:
                path = e.orig_filename
                if (
                    path != e.filename
                    or "\\" in path
                    or ":" in path
                    or any(
                        p in ("", ".", "..") for p in path.removesuffix("/").split("/")
                    )
                    or e.flag_bits & 1
                    or e.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or stat.S_IFMT(e.external_attr >> 16)
                    not in (0, stat.S_IFDIR if e.is_dir() else stat.S_IFREG)
                ):
                    raise OperationError("ZIP 含非法路径、链接、加密或不支持的条目")
                if not e.is_dir():
                    members.append(e)
            if not 1 <= len(members) <= 48:
                raise OperationError("请提交 1–48 个文件")
            roots = {e.filename.partition("/")[0] for e in members}
            strip = len(roots) == 1 and all("/" in e.filename for e in members)
            files = [
                {
                    "path": e.filename.partition("/")[2] if strip else e.filename,
                    "content": archive.read(e).decode("utf-8"),
                }
                for e in members
            ]
    except OperationError:
        raise
    except (
        ValueError,
        EOFError,
        OSError,
        RuntimeError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        raise OperationError("请提交有效的 Base64 ZIP，内容须为 UTF-8 文本") from exc
    if not valid(files, _FILES):
        raise OperationError("ZIP 中的文件不符合插件源码要求")
    return files


async def check_plugin_zip(archive_base64):
    return await check_plugin(await asyncio.to_thread(_zip_files, archive_base64))


def _installed_sources(folder):
    if not folder.is_dir() or folder.resolve() != folder:
        raise OperationError("插件目录不存在或为链接", 409)
    files = []
    size = 0
    for parent, dirs, names in os.walk(folder):
        dirs[:] = [
            d
            for d in dirs
            if not d.startswith(".")
            and d.lower() not in {"data", "config", "__pycache__"}
        ]
        for name in names:
            path = Path(parent) / name
            if path.suffix not in _EXTENSIONS or name.startswith("."):
                continue
            if not path.is_file() or path.resolve() != path:
                raise OperationError("不支持链接或特殊文件")
            with path.open("rb") as f:
                content = f.read(_MAX_SIZE - size + 1)
            size += len(content)
            if size > _MAX_SIZE or len(files) >= 48:
                raise OperationError("此插件超出复测大小或文件数限制", 413)
            try:
                text = content.decode("utf-8")
            except UnicodeError:
                raise OperationError("仅支持 UTF-8 源码") from None
            files.append({"path": path.relative_to(folder).as_posix(), "content": text})
    if not valid(files, _FILES):
        raise OperationError("不支持此插件的文件布局")
    return _sources(files)


async def test_existing_plugin(name, cases):
    _validate_name(name)
    manager = _manager()
    plugin = manager.plugins.get(name)
    if not plugin or not plugin.enabled:
        raise OperationError("插件未加载或已禁用", 409)
    sources = await asyncio.to_thread(
        _installed_sources, Path(manager._dir).resolve() / name
    )
    result = await asyncio.to_thread(_trial, name, sources, cases)
    return {**result, **_manifest(sources), "target": name, "snapshot": True}


def _write_package(folder, sources):
    folder.mkdir(parents=True)
    for path, content in sources.items():
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content)


def _trial(name, sources, cases):
    with tempfile.TemporaryDirectory(prefix="elaina-trial-") as temp:
        root = Path(temp).resolve()
        _write_package(root / "plugins" / name, sources)
        (root / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
        env = {
            k: os.environ[k]
            for k in ("SystemRoot", "WINDIR", "PATH", "LANG")
            if k in os.environ
        }
        env.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root))
        try:
            proc = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-X",
                    "utf8",
                    str(_WORKER),
                    str(FRAMEWORK_ROOT),
                    name,
                ],
                cwd=root,
                env=env,
                timeout=20,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return {"passed": False, "errors": ["试运行超过 20 秒，已终止测试进程"]}
        output = root / "result.json"
        if (
            proc.returncode
            or output.resolve() != output
            or not output.is_file()
            or output.stat().st_size > _MAX_SIZE
        ):
            raise OperationError("试运行进程异常或结果过大，未发布插件", 422)
        return json.loads(output.read_text(encoding="utf-8"))


def _manager():
    from core.application import get_app

    app = get_app()
    if app is None or app.plugin_manager is None:
        raise OperationError("插件管理器尚未就绪", 503)
    if current_allowed_bots() is not None:
        raise OperationError("插件部署需要框架全局机器人权限", 403)
    return app.plugin_manager


def _require_new(manager, name):
    target = Path(manager._dir).resolve() / name
    if (
        os.path.lexists(target)
        or name in manager.plugins
        or manager.is_load_disabled(name)
    ):
        raise OperationError(
            "目标目录已存在、已加载或已禁用。请改用新的插件名，不会覆盖已有插件", 409
        )
    return target


class PluginDelivery:
    def __init__(self, active):
        self.target = None
        self.active = active
        self.sources = None
        self.revision = None
        self.installed = False

    def _check_active(self, *, installed=False):
        if not self.active():
            raise OperationError("插件开发授权已失效", 401)
        if installed and not self.installed:
            raise OperationError("本次授权还没有安装插件，请先使用 test_plugin", 409)
        if self.installed and not installed:
            raise OperationError(
                "此授权已完成安装，新插件请更换 target 后重新测试", 409
            )

    async def status(self):
        manager = _manager()
        plugin = manager.plugins.get(self.target)
        return {
            "target": self.target,
            "tested_revision": self.revision,
            "installed_by_grant": self.installed,
            "loaded": plugin is not None,
            "enabled": bool(plugin and plugin.enabled),
            "handler_count": len(plugin.handlers) if plugin else 0,
            "handlers": [str(h["name"])[:100] for h in plugin.handlers[:100]]
            if plugin
            else [],
        }

    async def test(self, files, target, cases=None):
        if not self.active():
            raise OperationError("插件开发授权已失效", 401)
        _validate_name(target)
        _require_new(_manager(), target)
        self.target = target
        self.installed = False
        self.sources = self.revision = None
        sources = await asyncio.to_thread(_sources, files)
        self._check_active()
        result = await asyncio.to_thread(_trial, self.target, sources, cases or [])
        self._check_active()
        manifest = _manifest(sources)
        if result.get("passed") is True:
            self.sources = sources
            self.revision = manifest["revision"]
        return {**result, **manifest, "target": self.target}

    async def test_zip(self, archive_base64, target, cases=None):
        if not self.installed:
            self.sources = self.revision = None
        files = await asyncio.to_thread(_zip_files, archive_base64)
        return await self.test(files, target, cases)

    async def retest(self, cases):
        self._check_active(installed=True)
        status = await self.status()
        if not status["loaded"] or not status["enabled"]:
            raise OperationError("当前插件未加载或已停用", 409)
        # 使用已交付的源码快照，避免在宿主进程向线上机器人注入事件。
        result = await asyncio.to_thread(_trial, self.target, self.sources, cases)
        self._check_active(installed=True)
        return {**result, "snapshot_revision": self.revision, "live_status": status}

    async def install(self, revision):
        self._check_active()
        if not self.sources or revision != self.revision:
            raise OperationError("只能安装本次授权最近一次试运行通过的 revision", 409)
        manager = _manager()
        target = _require_new(manager, self.target)
        async with extension_install_lock(str(target)):
            with tempfile.TemporaryDirectory(
                dir=target.parent, prefix="_ai_dev_"
            ) as tmp:
                staged = Path(tmp) / self.target
                await asyncio.to_thread(_write_package, staged, self.sources)
                self._check_active()
                _require_new(manager, self.target)
                # 源码从通过测试的内存副本重新写入，不采用测试进程产生的文件。
                staged.rename(target)
                try:
                    if not await manager.reload(self.target, strict=True):
                        raise OperationError("插件加载未完成", 409)
                    self._check_active()
                except BaseException:
                    await manager.unload(self.target)
                    target.rename(staged)
                    raise
                self.installed = True
        return await self.status()

    def tools(self):
        return {
            "plugin_delivery_status": Tool(
                self.status,
                "查看本密钥最近一次试运行或安装的目录、版本及加载状态。首次试运行由你选择新目录。",
                read_only=True,
            ),
            "test_plugin": Tool(
                self.test,
                "自行选择未占用的插件目录名 target，提交完整 files，在临时进程加载与卸载，最多模拟 8 条指令，捕获回复。默认私聊、普通用户、预期命中。省略 cases 只测加载。会执行 Python，网络和文件操作可能真实发生。",
                {
                    "files": _FILES,
                    "target": string(48, pattern="^[a-z][a-z0-9_]{0,47}$"),
                },
                {"cases": _CASES},
            ),
            "test_plugin_zip": Tool(
                self.test_zip,
                "上传 ZIP 到临时目录执行插件试运行。传新目录名和最多 8 个用例。仅测试可信代码，文件和网络操作可能真实发生。",
                {
                    "archive_base64": _ARCHIVE,
                    "target": string(48, pattern="^[a-z][a-z0-9_]{0,47}$"),
                },
                {"cases": _CASES},
            ),
            "install_plugin": Tool(
                self.install,
                "将本次授权最后一次测试通过的插件安装到指定新目录并立即加载。会执行真实代码，禁止覆盖。",
                {"revision": string(64, pattern="^[0-9a-f]{64}$")},
            ),
            "test_installed_plugin": Tool(
                self.retest,
                "复测本次安装时的源码快照，返回线上加载状态及临时进程的模拟回复。不会向线上机器人分发事件。",
                {"cases": {**_CASES, "minItems": 1}},
            ),
        }


ZIP_TOOL = Tool(
    check_plugin_zip,
    "检查 ZIP 路径、文件大小、编码和 Python 语法，不导入插件或安装。",
    {"archive_base64": _ARCHIVE},
    read_only=True,
)
EXISTING_TEST_TOOL = Tool(
    test_existing_plugin,
    "在临时进程复测已启用的 main.py 插件磁盘源码，不复制运行数据和配置。会执行代码，仅测试可信插件。",
    {
        "name": string(48, pattern="^[a-z][a-z0-9_]{0,47}$"),
        "cases": {**_CASES, "minItems": 1},
    },
)
CHECK_TOOL = Tool(
    check_plugin,
    "检查插件相对路径、大小和 Python 语法。只编译，不导入或安装。",
    {"files": _FILES},
    read_only=True,
)
