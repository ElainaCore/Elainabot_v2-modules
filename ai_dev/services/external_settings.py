"""外部配置工具。只提交允许的字段差量，不传递原始文件或展开环境变量。"""

import asyncio
import copy
import hashlib
import json
import math
import os
import re
import stat
import tempfile
from pathlib import Path

import yaml

from core.base.config import cfg
from core.plugin.bot_scope import current_allowed_bots
from web.tools._plugin_mgr.shared import create_backup_archive

from .external_schema import BOOL, NAME, OBJECT, OperationError, Tool, choices, string

_MAX_BYTES = 256 * 1024
_REVISION = string(64, pattern=r"^[0-9a-f]{64}$")
_PRIVATE = re.compile(
    r"secret|password|passwd|passphrase|token|cookie|credential|signature|session|auth|headers?"
    r"|key(?!word)|salt|cert|private|bearer|passwd|pwd|admin|owner|superuser|permission|whitelist"
    r"|blacklist|allowlist|openid|appid|user_?id|group_?id|account|webhook|proxy|endpoint"
    r"|database|dsn|redis|mysql|host|url|path|shell|script|command|exec|mirror"
    r"|密码|密钥|令牌|凭证|口令|账号|账户|授权|鉴权|管理员|主人|白名单|黑名单|权限|地址|路径|命令",
    re.I,
)
_SECRET = re.compile(
    r"\$\{|[\x00-\x08\x0b\x0c\x0e-\x1f]|(?:https?|[a-z]+)://|Bearer\s|-----BEGIN "
    r"|(?:ead[kms]_|sk-|ghp_|AKIA)|(?:token|secret|password|api[_-]?key)\s*[:=]"
    r"|[A-Za-z0-9_+/=-]{28,}|\d{9,}",
    re.I,
)
_CONFIG_NAME = re.compile(
    r"(?:^|[._-])(?:config|settings?|options?|reply_templates)(?:$|[._-])|配置", re.I
)


def _revision(raw):
    return hashlib.sha256(raw).hexdigest()


def _read(path):
    if path.resolve() != path or not path.is_file() or path.stat().st_nlink != 1:
        raise OperationError("配置文件不存在或为链接", 404)
    with path.open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise OperationError("配置文件超过 256 KiB", 413)
    return data


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError
    return data


def _parse(raw, is_json):
    """保留 YAML 节点位置以便只替换指定标量。拒绝歧义键和共享节点。"""
    try:
        text = raw.decode("utf-8-sig")
        if is_json:
            data = json.loads(text, object_pairs_hook=_unique)
            nodes = {}
        else:
            nodes = {}

            def index(node, path):
                if len(path) > 24 or len(nodes) >= 8192:
                    raise ValueError
                nodes[path] = node
                if isinstance(node, yaml.MappingNode):
                    seen = set()
                    for k, v in node.value:
                        if (
                            not isinstance(k, yaml.ScalarNode)
                            or k.tag != "tag:yaml.org,2002:str"
                            or k.value in seen
                        ):
                            raise ValueError
                        seen.add(k.value)
                        index(v, (*path, k.value))
                elif isinstance(node, yaml.SequenceNode):
                    for i, v in enumerate(node.value):
                        index(v, (*path, i))

            if any(
                isinstance(t, (yaml.AliasToken, yaml.AnchorToken, yaml.TagToken))
                for t in yaml.scan(text)
            ):
                raise ValueError
            index(yaml.compose(text, Loader=yaml.SafeLoader), ())
            data = yaml.safe_load(text)
        if not isinstance(data, dict):
            raise ValueError
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode()
        return text, data, nodes
    except (yaml.YAMLError, ValueError, TypeError, RecursionError, OverflowError):
        raise OperationError(
            "配置格式不支持。请检查 UTF-8、映射结构、重复键及 YAML 引用", 422
        ) from None


def _yaml_edit(text, nodes, values):
    changes = []
    additions = {}
    for parts, value in values.items():
        node = nodes.get(parts)
        if node is None:
            # 只有框架白名单允许补入缺少的默认项。
            additions.setdefault(parts[0], {})[parts[1]] = value
            continue
        if not isinstance(node, yaml.ScalarNode):
            raise OperationError("仅支持单值配置")
        start, end = node.start_mark.index, node.end_mark.index
        replacement = json.dumps(value, ensure_ascii=False, allow_nan=False)
        if node.style in ("|", ">"):
            replacement += "\r\n" if "\r\n" in text else "\n"
        changes.append((start, end, replacement))
    extra = {}
    for section, fields in additions.items():
        parent = (section,) if (section,) in nodes else ()
        extra.setdefault(parent, {}).update(fields if parent else {section: fields})
    for parent, fields in extra.items():
        node = nodes[parent]
        if not isinstance(node, yaml.MappingNode):
            raise OperationError("框架配置分组类型异常", 409)
        if node.flow_style:
            start = node.start_mark.index + 1
            replacement = json.dumps(fields, ensure_ascii=False)[1:-1] + (
                ", " if node.value else ""
            )
        else:
            start = node.start_mark.index
            indent = " " * node.start_mark.column
            newline = "\r\n" if "\r\n" in text else "\n"
            replacement = "".join(
                f"{key}: {json.dumps(v, ensure_ascii=False)}{newline}{indent}"
                for key, v in fields.items()
            )
        changes.append((start, start, replacement))
    for start, end, value in sorted(changes, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _save(path, original, parsed, values, preview):
    text, data, nodes = parsed
    expected = copy.deepcopy(data)
    for parts, value in values.items():
        parent = expected
        for key in parts[:-1]:
            if isinstance(parent, dict):
                parent = parent.setdefault(key, {})
            else:
                parent = parent[key]
        parent[parts[-1]] = value
    is_json = path.suffix.lower() == ".json"
    if is_json:
        rendered = (
            json.dumps(expected, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        )
    else:
        rendered = _yaml_edit(text, nodes, values)
    proposed = rendered.encode(
        "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
    )
    if len(proposed) > _MAX_BYTES:
        raise OperationError("修改后配置超过 256 KiB", 413)
    _, check, _ = _parse(proposed, is_json)
    if json.dumps(expected, sort_keys=True) != json.dumps(check, sort_keys=True):
        raise OperationError("保存校验未通过，未写入配置", 422)
    if preview or not values:
        return {"saved": False, "revision": _revision(original)}
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
    try:
        temp.write_bytes(proposed)
        if _read(path) != original:
            raise OperationError("配置已变化，请重新读取", 409)
        backup = create_backup_archive(str(path), category="config")
        if not backup:
            raise OperationError("无法备份，未修改配置", 500)
        os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
        if _read(path) != original:
            raise OperationError("配置已变化，请重新读取", 409)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
    if _read(path) != proposed:
        raise OperationError("写入后配置已变化，请重新读取，勿重复提交", 409)
    return {"saved": True, "revision": _revision(proposed), "backup": Path(backup).name}


def _validate_changes(changes, revision, raw):
    if not 1 <= len(changes) <= 32:
        raise OperationError("请提交 1–32 个字段")
    if revision is not None and revision != _revision(raw):
        raise OperationError("配置版本已变化，请重新读取后核对修改", 409)


def _guarded(fn, *args):
    try:
        return fn(*args)
    except OperationError:
        raise
    except (ValueError, OSError, RuntimeError, OverflowError):
        raise OperationError(
            "配置处理失败，请核对文件状态和权限后再操作", 422
        ) from None


def _plugin_files(name):
    from .external_tools import _managed_plugin

    if current_allowed_bots() is not None:
        raise OperationError("插件配置需要框架全局机器人权限", 403)
    _, folder = _managed_plugin(name)
    files = {}
    for root in (folder / "config", folder / "data"):
        if root.resolve() != root or not root.is_dir():
            continue
        for path in root.iterdir():
            if (
                path.name.startswith(".")
                or path.suffix.lower() not in (".json", ".yaml", ".yml")
                or not path.is_file()
                or path.resolve() != path
                or path.stat().st_nlink != 1
                or (root.name == "data" and not _CONFIG_NAME.search(path.stem))
                or _PRIVATE.search(path.stem)
                or _SECRET.search(path.stem)
                or re.search(
                    r"(?:^|[._-])(?:example|sample|backup|users?|logs?|history|cache|state|records?)(?:$|[._-])",
                    path.stem,
                    re.I,
                )
            ):
                continue
            files[path.relative_to(folder).as_posix()] = path
    return files


async def list_plugin_configs(name):
    files = await asyncio.to_thread(_guarded, _plugin_files, name)
    return {"name": name, "files": sorted(files)}


def _visible_fields(data):
    fields = {}
    hidden = 0

    def visit(obj, parts):
        nonlocal hidden
        if len(parts) > 16:
            hidden += 1
        elif isinstance(obj, dict):
            for key, item in obj.items():
                if (
                    not key
                    or len(key) > 100
                    or not key.isprintable()
                    or key.isdecimal()
                    or _PRIVATE.search(key)
                    or _SECRET.search(key)
                ):
                    hidden += 1
                else:
                    visit(item, (*parts, key))
        elif isinstance(obj, list):
            for i, item in enumerate(obj):
                visit(item, (*parts, i))
        elif (
            type(obj) in (int, float, bool)
            and (type(obj) is bool or abs(obj) < 10**12)
            or isinstance(obj, str)
            and len(obj) <= 2000
            and not _SECRET.search(obj)
        ):
            pointer = "/" + "/".join(
                str(k).replace("~", "~0").replace("/", "~1") for k in parts
            )
            fields[pointer] = (parts, obj)
        else:
            hidden += 1

    visit(data, ())
    return fields, hidden


def _plugin_config(name, file, revision, changes, preview):
    path = _plugin_files(name).get(file)
    if not path:
        raise OperationError("此文件不在该插件的可用配置列表", 404)
    raw = _read(path)
    parsed = _parse(raw, path.suffix.lower() == ".json")
    fields, hidden = _visible_fields(parsed[1])
    response = {"name": name, "file": file, "revision": _revision(raw)}
    if changes is None:
        return {
            **response,
            "settings": {k: v for k, (_, v) in fields.items()},
            "hidden_count": hidden,
        }
    _validate_changes(changes, revision, raw)
    edits = {}
    changed = {}
    for pointer, value in changes.items():
        if pointer not in fields:
            raise OperationError("只可提交本次读取返回的字段路径", 403)
        parts, old = fields[pointer]
        if type(old) is float and type(value) is int and abs(value) < 10**12:
            value = float(value)
        if type(value) is not type(old):
            raise OperationError("配置值须与原字段类型一致")
        if isinstance(value, str) and (
            len(value) > 2000 or _SECRET.search(value) or "\0" in value
        ):
            raise OperationError("文本包含敏感内容、变量引用或超过 2000 字符")
        if type(value) in (int, float) and (
            abs(value) >= 10**12 or not math.isfinite(value)
        ):
            raise OperationError("数值超出范围")
        if value != old:
            edits[parts] = value
            changed[pointer] = {"before": old, "after": value}
    result = _save(path, raw, parsed, edits, preview)
    return {
        **response,
        **result,
        "changes": changed,
        "preview": preview,
        "reloaded": False,
    }


async def get_plugin_config(name, file):
    return await asyncio.to_thread(
        _guarded, _plugin_config, name, file, None, None, False
    )


async def update_plugin_config(name, file, revision, changes, preview=False):
    return await asyncio.to_thread(
        _guarded, _plugin_config, name, file, revision, changes, preview
    )


_SETTINGS = {
    "web.theme_gradient": (str, "linear-gradient(135deg, #5865f2, #7289da)"),
    "web.favicon_url": (str, ""),
    "web.framework_name": (str, "Elaina"),
    "web.pc_title_suffix": (str, "仪表盘"),
    "web.login_title_suffix": (str, "面板"),
    "statistics.enabled": (bool, True),
    "statistics.schedule_hour": (int, 4),
    "statistics.schedule_minute": (int, 0),
    "logging.wal_mode": (bool, True),
    "logging.record_raw_message": (bool, True),
    "logging.insert_interval": (int, 2),
    "logging.batch_size": (int, 0),
    "logging.retention_days": (int, 5),
}

_LIMITS = {
    "statistics.schedule_hour": (0, 23),
    "statistics.schedule_minute": (0, 59),
    "logging.insert_interval": (0, 3600),
    "logging.batch_size": (0, 100000),
    "logging.retention_days": (0, 3650),
}

_AUTOMATION = {
    "auto_update.enabled": (bool, False),
    "auto_update.interval_seconds": (int, 600),
    "pip.auto_install": (bool, True),
}
_LIMITS["auto_update.interval_seconds"] = (60, 604800)
_GRADIENT = re.compile(
    r"linear-gradient\(\s*(?:[0-9]{1,3}deg\s*,\s*)?#[a-fA-F0-9]{6}\s*,\s*#[a-fA-F0-9]{6}\s*\)"
)


def _framework_value(key, kind, value):
    if type(value) is not kind:
        raise OperationError("配置值类型不正确")
    if key in _LIMITS:
        low, high = _LIMITS[key]
        if not low <= value <= high:
            raise OperationError(f"配置值必须在 {low}–{high} 之间")
    if not isinstance(value, str):
        return
    if key == "web.theme_gradient":
        if not _GRADIENT.fullmatch(value):
            raise OperationError("主题仅支持双十六进制颜色的 linear-gradient，可带角度")
    elif key == "web.favicon_url":
        if value and (
            not re.fullmatch(
                r"(?:https://[a-zA-Z0-9.-]+)?/(?!/)[a-zA-Z0-9_./-]{1,220}", value
            )
            or ".." in value
        ):
            raise OperationError("图标请使用站内绝对路径或无参数的 HTTPS 图片地址")
    elif (
        len(value) > 80
        or any(c in "<>&" or not c.isprintable() for c in value)
        or _SECRET.search(value)
    ):
        raise OperationError("标题须为不含标记或变量引用的单行文本，最多 80 个字符")


def _framework_config(schema, revision, changes, preview):
    if changes is not None and current_allowed_bots() is not None:
        raise OperationError("修改框架设置需要框架全局机器人权限", 403)
    with cfg._rw_lock:
        path = Path(cfg._resolve_path("settings"))
        raw = _read(path)
        parsed = _parse(raw, False)
        settings, blocked = {}, []
        for key, (kind, default) in schema.items():
            group, field = key.split(".")
            section = parsed[1].get(group, {})
            if not isinstance(section, dict):
                blocked.append(key)
                continue
            value = section.get(field, default)
            if type(value) is not kind or (
                isinstance(value, str)
                and (re.search(r"\$\{", value) or len(value) > 512)
            ):
                blocked.append(key)
                continue
            if key == "web.favicon_url" and any(c in value for c in "@?#"):
                blocked.append(key)
                continue
            settings[key] = value
        if changes is None:
            return {
                "settings": settings,
                "protected": blocked,
                "revision": _revision(raw),
                "limits": {k: _LIMITS[k] for k in settings if k in _LIMITS},
            }
        _validate_changes(changes, revision, raw)
        edits, changed = {}, {}
        for key, value in changes.items():
            if key not in settings:
                raise OperationError("配置项未开放或受保护", 403)
            _framework_value(key, schema[key][0], value)
            if settings[key] != value:
                edits[tuple(key.split("."))] = value
                changed[key] = {"before": settings[key], "after": value}
        result = _save(path, raw, parsed, edits, preview)
        if result["saved"]:
            cfg._do_reload("settings", str(path), path.stat().st_mtime)
            if any(
                cfg.get("settings", key) != entry["after"]
                for key, entry in changed.items()
            ):
                raise OperationError(
                    "已写入配置，但运行时回读不一致，请先核对当前值", 409
                )
    return {
        **result,
        "changes": changed,
        "preview": preview,
        "restart_required": any(
            k.startswith(("statistics.schedule_", "logging.")) for k in changed
        ),
    }


async def get_framework_settings():
    return await asyncio.to_thread(
        _guarded, _framework_config, _SETTINGS, None, None, False
    )


async def update_framework_settings(revision, changes, preview=False):
    return await asyncio.to_thread(
        _guarded, _framework_config, _SETTINGS, revision, changes, preview
    )


async def set_framework_setting(key, value, revision=None, preview=False):
    result = await asyncio.to_thread(
        _guarded, _framework_config, _SETTINGS, revision, {key: value}, preview
    )
    return {**result, "key": key, "value": value}


async def get_framework_automation():
    return await asyncio.to_thread(
        _guarded, _framework_config, _AUTOMATION, None, None, False
    )


async def update_framework_automation(revision, changes, preview=False):
    return await asyncio.to_thread(
        _guarded, _framework_config, _AUTOMATION, revision, changes, preview
    )


_BATCH = {
    "revision": _REVISION,
    "changes": {
        **OBJECT,
        "description": "读取结果 settings 中的键及期望的新值，1–32 个，保持原类型。",
    },
}
_PREVIEW = {"preview": BOOL}
_PLUGIN = {"name": NAME, "file": string(240, minLength=1)}
_READ = ("GET /api/config",)
_WRITE = ("POST /api/config/save",)
SETTINGS_TOOLS = {
    "list_plugin_configs": Tool(
        list_plugin_configs,
        "列出指定插件可读取配置的相对路径，不包含业务数据文件。",
        {"name": NAME},
        interfaces=("POST /api/plugins/config-files",),
        read_only=True,
    ),
    "get_plugin_config": Tool(
        get_plugin_config,
        "读取指定插件已过滤的配置。settings 的键为可直接提交的 JSON Pointer，revision 用于并发校验。",
        _PLUGIN,
        interfaces=("POST /api/config-file/read",),
        read_only=True,
    ),
    "update_plugin_config": Tool(
        update_plugin_config,
        "按返回的字段路径和版本批量修改插件配置。preview=true 仅预览。保存前备份，不重载。",
        {**_PLUGIN, **_BATCH},
        _PREVIEW,
        ("POST /api/config-file/save",),
    ),
    "get_framework_settings": Tool(
        get_framework_settings,
        "读取框架标题、主题、统计与日志配置，返回 revision 和范围。",
        interfaces=_READ,
        read_only=True,
    ),
    "set_framework_setting": Tool(
        set_framework_setting,
        "修改一个开放的框架字段。建议带上刚读取的 revision。",
        {
            "key": choices(*_SETTINGS),
            "value": {"type": ["string", "integer", "boolean"]},
        },
        {"revision": _REVISION, **_PREVIEW},
        _WRITE,
    ),
    "update_framework_settings": Tool(
        update_framework_settings,
        "按版本批量修改框架设置，先整体验证再备份、写入和回读。preview=true 仅预览。",
        _BATCH,
        _PREVIEW,
        _WRITE,
    ),
    "get_framework_automation": Tool(
        get_framework_automation,
        "查看自动更新和依赖自动安装开关及检查间隔。",
        interfaces=_READ,
        read_only=True,
    ),
    "update_framework_automation": Tool(
        update_framework_automation,
        "设置自动更新与依赖安装策略。开启后可能自动执行安装或重启，需用户明确授权。",
        _BATCH,
        _PREVIEW,
        _WRITE,
    ),
}
