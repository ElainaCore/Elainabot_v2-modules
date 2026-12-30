"""框架 Hook 适配器 — Adapter 模式

封装对 Application._on_event 的运行时 monkey-patch 逻辑:
  - 补全 on_raw_event hook 的触发点 (框架已声明但未实装)
  - teardown 时安全还原原始方法
"""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from copy import copy
from typing import TYPE_CHECKING, Any

from .lib.task_group import BoundedTasks

if TYPE_CHECKING:
    from core.application import Application


class HookAdapter:
    """框架 Hook 适配器 (Adapter 模式)

    封装对 Application._on_event 的运行时 monkey-patch 逻辑:
      - 补全 on_raw_event hook 的触发点 (框架已声明但未实装)
      - teardown 时安全还原原始方法
    """

    _log: Any
    _bm: Application | None
    _patched: Callable[..., Coroutine[Any, Any, None]] | None
    _original_on_event: Callable[..., Coroutine[Any, Any, None]] | None

    def __init__(self, log: Any) -> None:
        self._log = log
        self._bm = None  # Application
        self._original_on_event = None
        self._patched = None
        self._tasks: BoundedTasks

    @staticmethod
    def _replace(bm, previous, replacement):
        # 启动时注册表可能尚未构造。热启停时只替换仍指向本回调的入口。
        registry = getattr(bm, '_bot_registry', None)
        targets = [bm, registry, getattr(registry, 'webhook', None)]
        targets.extend(getattr(bot, 'ws_client', None) for bot in bm._bots.values())
        for target in targets:
            if getattr(target, '_on_event', None) == previous:
                target._on_event = replacement

    def install(self, bm: Application) -> None:
        from core.module.hook import get_hook_manager

        if self._bm is not None:
            return
        hooks = get_hook_manager()
        self._bm = bm
        original = self._original_on_event = bm._on_event
        tasks = self._tasks = BoundedTasks(128)

        async def patched_on_event(event):
            bot = bm._bots.get(event.appid)
            if bot and hooks.has('on_raw_event'):
                # 主分发完成后会释放 event.raw，异步转换须持有独立的事件壳。
                await tasks.submit(hooks.emit, 'on_raw_event', copy(event), bot)
            await original(event)

        self._patched = patched_on_event
        self._replace(bm, original, patched_on_event)
        self._log.info('on_raw_event hook 已安装')

    async def uninstall(self) -> None:
        if self._bm is None:
            return
        try:
            self._replace(self._bm, self._patched, self._original_on_event)
        finally:
            self._bm = self._patched = self._original_on_event = None
            await self._tasks.close()
        self._log.info('on_raw_event hook 已卸载')
