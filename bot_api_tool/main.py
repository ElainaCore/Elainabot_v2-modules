"""机器人接口工具的模块生命周期。"""

from pathlib import Path

from core.application import get_app
from core.plugin.bot_scope import use_plugin_scope
from core.plugin.web_pages import register_page, register_route, unregister_page, unregister_route

from .panel import PREFIX, Panel

__module_meta__ = {
    'name': '机器人接口工具',
    'description': '查阅 QQ 机器人 OpenAPI，编辑、测试和保存请求',
    'version': '1.3.0',
    'author': 'ElainaBot',
}

_PAGE = 'bot-api-tool'
_MODULE = 'bot_api_tool'
_ASSETS = Path(__file__).with_name('assets')
_ICON = (
    '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    '<path d="m8 6-6 6 6 6m8-12 6 6-6 6m-2-14-4 16"/></svg>'
)
_panel: Panel | None = None


async def setup(ctx):
    global _panel
    app = get_app()
    if app is None:
        raise RuntimeError('框架未初始化')
    panel = Panel(app, Path(ctx.data_dir), _ASSETS)
    await panel.start()
    _panel = panel
    with use_plugin_scope(None):
        try:
            register_page(_PAGE, '机器人接口工具', source='module', source_name=_MODULE, icon=_ICON, html_file=str(_ASSETS / 'panel.html'))
            for method, path, handler in panel.routes:
                register_route(method, PREFIX + path, handler)
        except BaseException:
            await teardown()
            raise
    return panel


async def teardown():
    global _panel
    if _panel is None:
        return
    panel, _panel = _panel, None
    unregister_page(_PAGE)
    for method, path, _ in panel.routes:
        unregister_route(method, PREFIX + path)
    await panel.close()
