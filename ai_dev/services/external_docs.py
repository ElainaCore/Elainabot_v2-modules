"""按固定主题提供已安装框架的开发文档，不接受客户端文件路径。"""

import asyncio

from ..runtime import FRAMEWORK_ROOT
from .external_schema import OperationError, Tool, choices, integer

_DOCS = {
    "ai": ("AI.md", "AI 开发指南、完整插件示例与离线验证"),
    "plugins": ("plugins/README.md", "插件入门与常用命令"),
    "structure": ("plugins/structure.md", "入口、多文件、配置与生命周期"),
    "events": ("plugins/events.md", "消息事件、处理器、匹配与权限"),
    "messages": ("plugins/messages.md", "回复、媒体与主动消息"),
    "interactions": ("plugins/interactions.md", "按钮与交互回调"),
    "groups": ("plugins/groups.md", "群管理与成员事件"),
    "extensions": ("plugins/extensions.md", "扩展服务、Web 面板和路由"),
    "troubleshooting": ("plugins/troubleshooting.md", "加载、调试与故障排查"),
    "modules": ("modules/README.md", "框架模块与插件协作"),
    "event-hooks": ("modules/event-hooks.md", "事件钩子"),
    "group-lifecycle": ("modules/group-lifecycle.md", "群生命周期"),
    "connection-status": ("modules/connection-status.md", "机器人连接状态"),
    "image-hosting": ("modules/image-hosting.md", "图床服务"),
}


def _path(doc_id):
    path = FRAMEWORK_ROOT / "docs" / _DOCS[doc_id][0]
    if path.resolve() == path and path.is_file() and path.stat().st_size <= 512 * 1024:
        return path
    return None


async def _list_docs():
    def collect():
        return [
            {
                "doc_id": key,
                "title": title,
                "path": f"docs/{relative}",
                "available": bool(_path(key)),
            }
            for key, (relative, title) in _DOCS.items()
        ]

    return {"documents": await asyncio.to_thread(collect)}


async def _read_doc(doc_id, start_line=1, limit=100):
    def read():
        path = _path(doc_id)
        if not path:
            raise OperationError(
                "此框架未提供该文档，请查看 plugin-development 内置示例", 404
            )
        lines = path.read_text(encoding="utf-8-sig").splitlines()
        if start_line > len(lines):
            raise OperationError("起始行超过文档长度")
        end = min(start_line - 1 + limit, len(lines))
        return {
            "doc_id": doc_id,
            "title": _DOCS[doc_id][1],
            "content": "\n".join(lines[start_line - 1 : end]),
            "start_line": start_line,
            "next_line": end + 1 if end < len(lines) else None,
            "total_lines": len(lines),
        }

    return await asyncio.to_thread(read)


TOOLS = {
    "list_dev_docs": Tool(
        _list_docs, "列出当前框架的开发文档主题和可用状态。", read_only=True
    ),
    "read_dev_doc": Tool(
        _read_doc,
        "按主题读取开发文档。start_line 从 1 开始，续读时传上次返回的 next_line。",
        {"doc_id": choices(*_DOCS)},
        {"start_line": integer(1, 524288), "limit": integer(1, 200)},
        read_only=True,
    ),
}
