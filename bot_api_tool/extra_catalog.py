"""框架运行时路由与现有开放平台管理页使用的请求模板。"""


def _entry(target, category, method, route, name='', **fields):
    return {
        'id': f'{target}:{method}:{route}',
        'target': target,
        'category': category,
        'method': method,
        'route': route,
        'name': name or route,
        'body': None,
        'query': {},
        'fields': {},
        'examples': {},
        **fields,
    }


def _platform(category, name, path, body=None, *, query=None, note='', **options):
    return _entry(
        'platform',
        category,
        'GET' if query is not None else 'POST',
        path,
        name,
        body=body,
        query=query or {},
        note=note,
        **options,
    )


_ACCOUNT = '开放平台管理'
_FEEDBACK = '反馈与通知'
_SCOPE = '群管理与使用范围'
_DEV = '开发与事件订阅'
_TEAM = '协助者管理'
_REPORT = '数据报表'
_REPORT_NOTE = 'data_range 取 0、1、2 分别查询近 7、14、30 天。data_type 取 0、1、2、3 分别表示频道、消息、群和单聊。'
# 与管理页保持一致。null 在发送时填入数值型 AppID，空字符串填入字符串型 AppID。
_ASSISTANT_HEADER = {'sub_platform_id': 1904619620, 'appid': None}
_ASSISTANT_ROLES = {'header': _ASSISTANT_HEADER, 'id': {'uin': ''}, 'roles': [5002]}
_ROLE_NOTE = 'id.uin 填写协助者 QQ 号字符串。roles 中 5001 表示运营权限，5002 表示开发权限。'
_PROFILE = {'bot_appid': None, 'name': '', 'avatar_id': '', 'desc': ''}
_WEBHOOK = {'bot_appid': None, 'action': 1, 'webhook_url': ''}
_FEEDBACK_PAGE = {'bot_appid': None, 'start_time': None, 'end_time': None, 'page': 1, 'page_size': 20}


def _panel_example(scope):
    item = {'name': '帮助', 'desc': '查看帮助', 'type': 'command', 'only_admin': False, 'disabled': False}
    return {
        'bot_appid': None,
        'filter': {'panel': 1},
        'panel': [{'panel_id': '', 'scope': scope, 'version': 0, 'panel': {'items': [item]}}],
    }


PLATFORM_CATALOG = [
    _platform(_ACCOUNT, '查询当前开发者资料', '/bopen/v2/get_audit_developer_info', {}),
    _platform(
        _ACCOUNT,
        '查询机器人列表',
        '/cgi-bin/v2/info/list_bots',
        {'developer_id': '', 'filter': {'create_remain': 1, 'online_state': 1, 'page_limit': 100}},
    ),
    _platform(
        _ACCOUNT,
        '查询菜单、指令面板和机器人资料',
        '/cgi-bin/v2/info/query',
        {'bot_appid': None, 'filter': {'menus': 1, 'panels': 1}},
        examples={'资料、隐私协议和在线状态': {'bot_appid': None, 'filter': {'base_info': 1, 'private_proto': 1, 'developer_info': 1, 'online_state': 1}}},
    ),
    _platform(
        _ACCOUNT,
        '修改菜单和指令面板',
        '/cgi-bin/v2/info/panel_menu/modify',
        {
            'bot_appid': None,
            'filter': {'menu': 1},
            'menu': [{'menu_id': '', 'version': 0, 'menu': {'items': [{'name': '帮助', 'type': 'send_message', 'send_message': '帮助', 'disabled': False}]}}],
        },
        examples={'单聊指令面板': _panel_example('c2c'), '群聊指令面板': _panel_example('group')},
        note='请先查询当前配置，填写对应 ID 和最新 version。提交完整的 items 列表，每份配置最多 20 条。',
        confirm=True,
    ),
    _platform(_ACCOUNT, '查询官方头像列表', '/cgi-bin/v2/info/official/query', {}),
    _platform(
        _ACCOUNT,
        '修改机器人资料',
        '/cgi-bin/v2/info/modify',
        {**_PROFILE, 'filter': {'name': 1, 'avatar': 0, 'desc': 0}},
        examples={
            '修改简介': {**_PROFILE, 'filter': {'name': 0, 'avatar': 0, 'desc': 1}},
            '修改头像': {**_PROFILE, 'filter': {'name': 0, 'avatar': 1, 'desc': 0}},
            '修改功能介绍图': {**_PROFILE, 'filter': {'name': 0, 'avatar': 0, 'desc': 0, 'feature_preview': 1}, 'preview_items': [{'upload_id': ''}]},
        },
        note='默认修改名称。头像和介绍图可先用框架接口「上传机器人头像或介绍图」获取 upload_id。',
        confirm=True,
    ),
    _platform(
        _ACCOUNT,
        '提交隐私协议联系邮箱',
        '/cgi-bin/v2/info/private_proto/modify',
        {'bot_appid': None, 'contact_email': ''},
        confirm=True,
    ),
    _platform(
        _ACCOUNT,
        '创建机器人',
        '/cgi-bin/v2/bot/create',
        {'name': '', 'avatar_id': '', 'desc': ''},
        note='使用当前开发者主体创建，返回的 create_id 用于查询创建结果。',
        confirm=True,
    ),
    _platform(
        _ACCOUNT,
        '查询机器人创建结果',
        '/cgi-bin/v2/bot/create/query_result',
        {'create_id': ''},
        note='按创建回包中的 poll_interval_ms 和 poll_max_times 查询，ret_code 为 3 表示创建成功。',
    ),
    _platform(
        _ACCOUNT,
        '撤回机器人注销',
        '/cgi-bin/v2/info/delete',
        {'op': 2, 'bot_appid': None},
        reference_only=True,
        note='仅供查阅。请在开放平台的机器人列表中核对账号并撤回注销。',
    ),
    _platform(
        _FEEDBACK,
        '查询用户反馈列表',
        '/cgi-bin/v2/feedback/list',
        _FEEDBACK_PAGE,
        fields={'feedback_types': [1], 'statuses': [0]},
        examples={'未处理的问题反馈': {**_FEEDBACK_PAGE, 'feedback_types': [1], 'statuses': [0]}, '功能建议': {**_FEEDBACK_PAGE, 'feedback_types': [2]}},
        note='时间为 Unix 秒，null 按浏览器本地时间取含今天的近 7 天。feedback_types 中 1 为问题、2 为建议。statuses 中 0 未处理、1 已处理、2 暂不处理。',
    ),
    _platform(
        _FEEDBACK,
        '修改用户反馈处理状态',
        '/cgi-bin/v2/feedback/modify',
        {'bot_appid': None, 'ids': [''], 'target_status': 1},
        examples={'暂不处理': {'bot_appid': None, 'ids': [''], 'target_status': 2}},
        note='ids 填写反馈 ID 字符串列表。1 表示已处理，2 表示暂不处理，平台不支持改回未处理。',
        confirm=True,
    ),
    _platform(
        _FEEDBACK,
        '查询开放平台通知',
        '/pb/AppFetchPrivateMsg',
        {'receiver': '', 'page_num': 0, 'page_size': 10, 'appType': 2},
        note='首页为第 0 页。receiver 留空使用当前开发者主体。',
    ),
    _platform(
        _FEEDBACK,
        '标记平台通知已读',
        '/pb/AppOperatePrivateMsg',
        {'operator': '', 'operation': 1, 'privateMsgs': [{'status': 1}]},
        note='复制查询返回的完整通知对象到 privateMsgs，将每条 status 改为 1。operator 留空使用当前开发者主体。',
        confirm=True,
    ),
    _platform(
        _SCOPE,
        '查询群管理能力和使用范围',
        '/cgi-bin/v2/bot_scope_manager/scope_cfg/query',
        {'bot_appid': None, 'query_filter': {'scope_config': 1, 'white_list': 1, 'search_config': 1, 'group_admin_config': 1}},
    ),
    _platform(
        _SCOPE,
        '查询机器人所在群列表',
        '/cgi-bin/v2/bot_scope_manager/bot_group_list/query',
        {'bot_appid': None, 'paging_cookie': '', 'page_size': 20},
    ),
    _platform(
        _SCOPE,
        '配置群管理能力和搜索展示',
        '/cgi-bin/v2/bot_scope_manager/dev_capability/modify',
        {
            'bot_appid': '',
            'set_dev_filter': {'set_group_admin_config': 1},
            'group_admin_action': {'admin_scope': 1, 'add_group_ids': [], 'remove_group_ids': [], 'switches': []},
        },
        examples={'允许搜索': {'bot_appid': None, 'set_dev_filter': {'set_search_config': 1}, 'bot_search_config': {'bot_search_status': 1}}},
        note='先查询当前配置。admin_scope 为 1 时设置白名单群，2 为其他群。switches 每项包含 switch_id 和 current_value（1 开启，2 关闭）。',
        confirm=True,
    ),
    _platform(
        _SCOPE,
        '修改好友、群聊和频道使用范围',
        '/cgi-bin/v2/bot_scope_manager/usage_scope/modify',
        {
            'bot_appid': None,
            'set_scope_filter': {'set_friend_scope': 1, 'set_group_scope': 0, 'set_channel_scope': 0},
            'friend_scope_config': {'allow_others_add_friend': 2, 'friend_add_scope': 1},
        },
        examples={
            '群聊范围': {
                'bot_appid': None,
                'set_scope_filter': {'set_friend_scope': 0, 'set_group_scope': 1, 'set_channel_scope': 0},
                'group_scope_config': {'allow_be_added_to_group': 2},
            },
            '频道范围': {
                'bot_appid': None,
                'set_scope_filter': {'set_friend_scope': 0, 'set_group_scope': 0, 'set_channel_scope': 1},
                'channel_scope_config': {'allow_be_added_to_channel': 2},
            },
        },
        note='allow 开头的字段取 1 关闭、2 开启。公开服务范围需先完成主体认证和隐私协议审核。',
        confirm=True,
    ),
    _platform(
        _SCOPE,
        '修改好友测试白名单',
        '/cgi-bin/v2/bot_scope_manager/white_list/modify',
        {'bot_appid': None, 'whitelist_filter': {'set_friend_whitelist': 1}, 'friend_whitelist': {'white_ids': []}},
        note='white_ids 填写数值型 QQ 号。set_friend_whitelist 为 1 添加、2 移除。',
        confirm=True,
    ),
    _platform(
        _DEV,
        '查询开发设置',
        '/cgi-bin/v2/bot_dev_setting/query',
        {'bot_appid': None, 'filter': {'ip_whitelist_info': 1, 'connect_info': 1, 'event': 1, 'sensitive_alert': 1}},
    ),
    _platform(
        _DEV,
        '查询事件订阅列表',
        '/cgi-bin/v2/event_subscirption/list',
        {'bot_appid': None},
        note='使用返回的 events 中的 id 配置订阅，is_subscribed 表示当前是否已订阅。可在「官方接口」搜索事件名查看群状态变更示例。',
    ),
    _platform(
        _DEV,
        '修改接入方式和事件订阅',
        '/cgi-bin/v2/bot_dev_setting/connect_info/modify',
        _WEBHOOK,
        examples={
            '设置 Webhook 事件订阅': {**_WEBHOOK, 'filter': {'event': 1}, 'event': {'all_subscription': False, 'event_ids': []}},
            '切换为 WebSocket': {'bot_appid': None, 'action': 3},
        },
        note='Webhook 需填写可校验的回调地址。修改订阅前先查订阅列表，event_ids 填写要保留的全部事件 ID，空数组可能取消所有订阅。',
        confirm=True,
    ),
    _platform(
        _DEV,
        '修改 IP 白名单',
        '/cgi-bin/v2/bot_dev_setting/ip_whitelist/modify',
        {'bot_appid': None, 'action': 1, 'ip_addresses': ['']},
        note='填写单个 IPv4 地址。action 为 1 添加、2 移除。',
        confirm=True,
    ),
    _platform(
        _DEV,
        '修改敏感权限提醒用户',
        '/cgi-bin/v2/bot_dev_setting/sensitive_alert/user/modify',
        {'bot_appid': None, 'action': 1, 'uins': []},
        note='uins 填写数值型 QQ 号。action 为 1 添加、2 移除。',
        confirm=True,
    ),
    _platform(
        _DEV,
        '修改敏感权限提醒群',
        '/cgi-bin/v2/bot_dev_setting/sensitive_alert/group/modify',
        {'bot_appid': None, 'action': 1, 'group_codes': []},
        note='group_codes 填写数值型群号。action 为 1 添加、2 移除。',
        confirm=True,
    ),
    _platform(_DEV, '检查官方助手好友状态', '/cgi-bin/v2/bot_dev_setting/helper/check', {}),
    _platform(_DEV, '添加官方助手好友', '/cgi-bin/v2/bot_dev_setting/helper/add', {}, confirm=True),
    _platform(
        _DEV,
        '重置机器人 AppSecret',
        '/cgi-bin/v2/bot_dev_setting/secret/reset',
        {'bot_appid': None},
        reference_only=True,
        note='仅供查阅。请在开放平台的开发设置中重置并妥善保存新密钥。',
    ),
    _platform(_TEAM, '查询协助者列表', '/bopen/v2/member/getlist', {'header': _ASSISTANT_HEADER}),
    _platform(_TEAM, '添加协助者', '/bopen/v2/member/add', _ASSISTANT_ROLES, note=_ROLE_NOTE, confirm=True),
    _platform(_TEAM, '移除协助者', '/bopen/v2/member/del', {'header': _ASSISTANT_HEADER, 'id': {'uin': ''}}, confirm=True),
    _platform(_TEAM, '添加协助者权限', '/bopen/v2/role/add', _ASSISTANT_ROLES, note=_ROLE_NOTE, confirm=True),
    _platform(_TEAM, '移除协助者权限', '/bopen/v2/role/delete', _ASSISTANT_ROLES, note=_ROLE_NOTE + '请至少保留一种权限。', confirm=True),
    _platform(
        _REPORT,
        '查询机器人数据报表',
        '/cgi-bin/v2/datareport/query',
        {'bot_appid': None, 'data_range': 0, 'data_type': 1, 'scene_id': 1},
        note=_REPORT_NOTE,
    ),
    _platform(
        _REPORT,
        '导出机器人数据报表',
        '/cgi-bin/v2/datareport/export',
        query={'bot_appid': '', 'data_type': '1', 'data_range': '0', 'scene_id': '1'},
        note=_REPORT_NOTE,
    ),
]

PLATFORM_ROUTES = frozenset((entry['method'], entry['route']) for entry in PLATFORM_CATALOG if not entry.get('reference_only'))

_CATEGORIES = {
    'auth': '登录与会话',
    'bots': '机器人与系统',
    'bot': '机器人与系统',
    'robot': '机器人与系统',
    'system': '机器人与系统',
    'message': '消息和群管理',
    'media': '消息和群管理',
    'statistics': '统计和日志',
    'logs': '统计和日志',
    'plugins': '插件和模块',
    'modules': '插件和模块',
    'market': '插件和模块',
    'web-pages': '插件和模块',
    'config': '配置和更新',
    'config-file': '配置和更新',
    'update': '配置和更新',
    'openapi': '开放平台转接',
    'database': '数据库',
}

_REFERENCE = {
    ('GET', '/ws/panel'): 'WebSocket 推送入口，请用 WebSocket 客户端连接。',
    ('GET', '/api/sse/panel'): 'SSE 长连接入口，请用支持事件流的客户端连接。',
    ('POST', '/'): 'QQ Webhook 接收入口，由 QQ 平台提供签名的回调调用。',
    ('POST', '/api/auth/login'): '登录入口，由管理后台登录页面提交凭证。',
    ('POST', '/api/auth/logout'): '退出登录入口，由管理后台退出操作调用。',
    ('POST', '/api/openapi/v2/proxy'): '开放平台的转发入口。可在「平台管理」目录选择具体业务请求。',
}

_SCHEMAS: dict[tuple[str, str], dict] = {
    ('GET', '/health'): {'name': '框架健康检查'},
    ('GET', '/api/bots'): {'name': '查询框架机器人列表'},
    ('GET', '/api/system/info'): {'name': '查询框架系统信息'},
    ('GET', '/api/system/dependencies'): {'name': '查询框架依赖'},
    ('GET', '/api/plugins/scan'): {'name': '查询插件列表'},
    ('GET', '/api/modules/scan'): {'name': '查询模块列表'},
    ('GET', '/api/web-pages'): {'name': '查询扩展页面列表'},
    ('GET', '/api/web-pages/{key}'): {'name': '读取扩展页面 HTML'},
    ('GET', '/api/robot/info'): {'name': '查询机器人公开资料', 'query': {'appid': ''}},
    ('GET', '/api/logs/{log_type}'): {'name': '读取框架日志', 'query': {'page': '1', 'size': '50'}},
    ('GET', '/api/statistics/chart'): {'name': '查询统计图表', 'query': {'days': '7', 'appid': ''}},
    ('POST', '/api/message/chats'): {
        'name': '查询会话列表',
        'body': {'type': 'group', 'appid': '', 'search': '', 'page': 1, 'page_size': 20},
    },
    ('POST', '/api/message/history'): {
        'name': '查询消息历史',
        'body': {'chat_type': 'group', 'chat_id': '', 'appid': '', 'limit': 20, 'include_raw': False},
        'fields': {'cursor': '', 'before_date': ''},
    },
    ('POST', '/api/message/send'): {
        'name': '通过框架发送消息',
        'body': {'chat_type': 'group', 'chat_id': '', 'appid': '', 'msg_type': 'text', 'content': ''},
        'fields': {'msg_id': '', 'message_reference_id': ''},
    },
    ('POST', '/api/message/recall'): {
        'name': '通过框架撤回消息',
        'body': {'chat_type': 'group', 'chat_id': '', 'appid': '', 'message_id': ''},
    },
    ('POST', '/api/message/nickname'): {'name': '查询缓存昵称', 'body': {'user_id': ''}},
    ('POST', '/api/message/nicknames'): {'name': '批量查询缓存昵称', 'body': {'user_ids': []}},
    ('POST', '/api/message/group-info/refresh'): {'name': '刷新群资料和机器人群状态', 'body': {'group_id': '', 'appid': ''}},
    ('POST', '/api/message/group-announces'): {'name': '查询群公告列表', 'body': {'group_id': '', 'appid': '', 'cursor': '', 'limit': 10}},
    ('POST', '/api/message/group-members'): {'name': '查询框架群成员记录', 'body': {'group_id': '', 'appid': ''}},
    ('POST', '/api/message/group-roles'): {'name': '查询群成员角色', 'body': {'group_id': '', 'appid': '', 'user_ids': []}},
    ('POST', '/api/message/user-groups'): {'name': '查询用户所在群记录', 'body': {'user_id': '', 'appid': ''}},
    ('POST', '/api/message/group-member/mute'): {'name': '设置群成员禁言', 'body': {'group_id': '', 'user_id': '', 'appid': '', 'minutes': 30}},
    ('GET', '/api/message/group-info/auto-refresh'): {'name': '读取群资料自动刷新状态'},
    ('GET', '/api/openapi/menu-panel/bots'): {'name': '查询菜单面板支持的机器人'},
    ('GET', '/api/openapi/menu-panel/menu'): {'name': '查询当前全局菜单', 'query': {'appid': ''}},
    ('GET', '/api/openapi/menu-panel/panels'): {'name': '查询指令面板列表', 'query': {'appid': '', 'scope': 'c2c', 'cursor': '', 'limit': '20'}},
    ('GET', '/api/openapi/menu-panel/panel'): {'name': '查询指令面板详情', 'query': {'appid': '', 'panel_id': ''}},
    ('POST', '/api/openapi/v2/status'): {'name': '检查开放平台扫码登录状态', 'body': {'user_id': 'web_user'}},
    ('POST', '/api/openapi/v2/developers'): {'name': '查询已授权的开发者主体', 'body': {'user_id': 'web_user'}},
    ('POST', '/api/openapi/v2/webhook-suggest'): {'name': '获取建议的 Webhook 地址', 'body': {'user_id': 'web_user', 'appid': ''}},
    ('POST', '/api/openapi/v2/upload-avatar'): {
        'name': '上传机器人头像或介绍图',
        'body_mode': 'multipart',
        'file_field': 'file',
        'body': {'user_id': 'web_user', 'bot_appid': '', 'type': '2'},
        'examples': {
            '创建时上传头像': {'user_id': 'web_user', 'bot_appid': '0', 'type': '1'},
            '上传功能介绍图': {'user_id': 'web_user', 'bot_appid': '', 'type': '3'},
        },
        'note': '附加一张不超过 2 MiB 的图片，返回 upload_id 后再创建机器人或修改资料。',
    },
}


def framework_catalog(app):
    """读取当前 aiohttp 与扩展注册表，不读取 handler 内部数据。"""
    from core.plugin.web_pages import get_routes

    result = []
    http = getattr(app, 'web_app', None)
    if http is not None:
        registered = {(route.method, route.resource.canonical) for route in http.router.routes() if route.resource is not None}
        for method, path in sorted(registered):
            if path == '/api/ext/{tail}' or (path not in ('/', '/health', '/ws/panel') and not path.startswith('/api/')):
                continue
            if method == 'HEAD' and ('GET', path) in registered:
                continue
            reference = _REFERENCE.get((method, path))
            group = _CATEGORIES.get(path.split('/')[2] if path.startswith('/api/') else '', '框架接入')
            result.append(
                _entry(
                    'framework',
                    group,
                    method,
                    path,
                    **{
                        'reference_only': bool(reference),
                        'note': reference or '',
                        **_SCHEMAS.get((method, path), {}),
                    },
                )
            )
    for route in sorted(get_routes(), key=lambda item: (item['path'], item['method'])):
        note = '沿用该扩展的管理后台登录验证。' if route['auth'] else '该扩展入口允许免登录。'
        owner = route.get('owner')
        if owner:
            note = f'注册来源：{owner}。{note}'
        result.append(_entry('framework', '扩展动态路由', route['method'], route['path'], note=note))
    return result
