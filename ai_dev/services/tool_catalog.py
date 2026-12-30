"""内置开发工具的声明和目录。定义顺序即模型收到的工具顺序。"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Tool:
    name: str
    handler: Callable[..., Awaitable[dict]] | None
    description: str
    parameters: dict
    # dev 默认可用，其他模式必须逐个声明。
    modes: tuple[str, ...] = ()
    reusable: bool = False
    verification: bool = False
    change: Literal["", "path", "config"] = ""
    success_key: str = ""
    failure_key: str = ""

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def succeeded(self, result: dict) -> bool:
        if self.failure_key and result.get(self.failure_key):
            return False
        return not self.success_key or result.get(self.success_key) is True


class ToolCatalog:
    """从同一组定义生成可见工具、分发函数和执行策略。"""

    def __init__(self, definitions: Iterable[Tool]):
        self.tools: dict[str, Tool] = {}
        self.schemas: list[dict] = []
        self.handlers: dict[str, Callable[..., Awaitable[dict]]] = {}
        for tool in definitions:
            if tool.name in self.tools:
                raise ValueError(f"工具重复注册: {tool.name}")
            if not set(tool.modes) <= {"analyze", "reader", "review"}:
                raise ValueError(f"未知工具模式: {tool.name}")
            if tool.change and tool.modes:
                raise ValueError(f"写入工具仅可用于开发模式: {tool.name}")
            if not callable(tool.handler) and tool.name != "update_plan":
                raise ValueError(f"工具缺少处理函数: {tool.name}")
            self.tools[tool.name] = tool
            self.schemas.append(tool.schema())
            if tool.handler is not None:
                self.handlers[tool.name] = tool.handler

    def for_mode(self, mode: str) -> list[dict]:
        if mode == "dev":
            return list(self.schemas)
        if mode not in {"reader", "review"}:
            mode = "analyze"
        return [
            schema
            for schema in self.schemas
            if mode in self.tools[schema["function"]["name"]].modes
        ]

    def batch_names(self) -> set[str]:
        return {
            name
            for name, tool in self.tools.items()
            if "analyze" in tool.modes and tool.handler is not None and name != "batch_read"
        }

    def succeeded(self, event: dict) -> bool:
        result = event.get("result")
        if not isinstance(result, dict):
            return result is not None
        if result.get("error") or result.get("ok") is False or result.get("success") is False:
            return False
        tool = self.tools.get(str(event.get("name") or ""))
        return tool.succeeded(result) if tool else True
