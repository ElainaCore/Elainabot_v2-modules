"""聊天与工具执行共用的回调类型和异常。"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

from ..policy import AIServiceError

ToolHandler = Callable[[str, dict], Awaitable[dict] | dict]
CompletionValidator = Callable[[str, list[dict]], str | None]


class AIToolTimeoutError(RuntimeError):
    """Tool timeout must not trigger provider failover and repeat side effects."""


# 该异常名已由 service 公开导出，保留调用方依赖的类型名称。
class AIExecutionIncomplete(AIServiceError):  # noqa: N818
    """表示 Agent 未完成必要操作。"""

    execution_incomplete = True
