"""模块位置与旧版 AI 开发的机器人绑定兼容。"""

from functools import wraps
from pathlib import Path

from core.plugin.bot_scope import plugin_bot_scope

MODULE_DIR = Path(__file__).resolve().parent
MODULE_NAME = MODULE_DIR.name
FRAMEWORK_ROOT = MODULE_DIR.parents[1]
LEGACY_PLUGIN_NAMES = ("ai_dev", "AI开发插件")


def use_previous_bot_binding(handler):
    """按既有绑定执行请求，无需把路由或模块注册为插件。"""

    @wraps(handler)
    async def wrapped(request):
        from core.application import get_app

        app = get_app()
        manager = app.plugin_manager if app is not None else None
        if manager is None:
            return await handler(request)
        name = next(
            (name for name in LEGACY_PLUGIN_NAMES if manager._plugin_bots.get(name)),
            LEGACY_PLUGIN_NAMES[0],
        )
        with plugin_bot_scope(manager, name):
            return await handler(request)

    return wrapped
