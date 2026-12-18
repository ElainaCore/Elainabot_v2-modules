"""QQ OpenAPI 路由及请求模板。文档链接与模板一起维护。"""

import re

_DOCS = 'https://bot.q.qq.com/wiki/develop/api-v2/'
_SDK_DOCS = 'https://github.com/tencent-connect/bot-docs/blob/main/docs/develop/pythonsdk/api/'
_GO_SDK = 'https://github.com/tencent-connect/botgo/blob/master/openapi/v1/'
CATALOG: list[dict] = []


def endpoint(group, name, method, route, *, doc='', body=None, fields=None, query=None, examples=None, note='', access='', events=None):
    key = re.sub(r'[^a-zA-Z0-9_]+', '_', route).strip('_')
    CATALOG.append(
        {
            'id': f'{key}.{method.lower()}',
            'category': group,
            'name': name,
            'method': method,
            'route': route,
            'doc': doc if doc.startswith('https://') else _DOCS + (doc or f'autogen/api/{key}.{method.lower()}.html'),
            'body': body,
            'fields': fields or {},
            'query': query or {},
            'examples': examples or {},
            'note': note,
            'access': access,
            'events': events or [],
        }
    )


_MESSAGE = '消息收发'
_MEDIA = '富媒体与素材'
_GROUP = 'QQ群管理'
_PANEL = '菜单与指令面板'
_CHANNEL = '频道与子频道'
_MEMBER = '频道成员与权限'
_CONTENT = '频道内容管理'
_ACCESS = '鉴权与接入'
_CHANNEL_DOC = 'server-inter/channel/'
_CHANNEL_MESSAGE = _CHANNEL_DOC + 'message/'

_TEST_TEXT = '你好，这是一条接口测试消息。'
_KEYBOARD = {
    'content': {
        'rows': [
            {
                'buttons': [
                    {
                        'id': 'test',
                        'render_data': {'label': '测试按钮', 'visited_label': '已点击', 'style': 1},
                        'action': {'type': 1, 'permission': {'type': 2}, 'data': 'test', 'unsupport_tips': '当前客户端暂不支持'},
                    }
                ]
            }
        ]
    }
}
_MARKDOWN = {'content': '**接口测试**'}
_CARD = {'type': 'tuwen', 'content': {'title': '', 'description': '', 'url': '', 'pic_url': ''}}
_SUBSCRIBE_KEYBOARD = {
    'content': {
        'rows': [
            {
                'buttons': [
                    {
                        'id': 'subscribe',
                        'render_data': {'label': '订阅', 'visited_label': '已订阅', 'style': 1},
                        'action': {'type': 4, 'permission': {'type': 2}, 'subscribe_data': {'template_ids': [{'custom_template_id': ''}]}},
                    }
                ]
            }
        ]
    }
}
_C2C_FIELDS = {
    'msg_id': '',
    'event_id': '',
    'msg_seq': 1,
    'markdown': _MARKDOWN,
    'keyboard': _KEYBOARD,
    'media': {'file_info': ''},
    'message_reference': {'message_id': ''},
    'card': _CARD,
    'subscribe_id': '',
    'prompt_keyboard': {
        'keyboard': {
            'content': {
                'rows': [
                    {
                        'buttons': [
                            {
                                'id': 'prompt',
                                'render_data': {'label': '帮助', 'visited_label': '帮助', 'style': 1},
                                'action': {'type': 2, 'data': '帮助', 'enter': True},
                            }
                        ]
                    }
                ]
            }
        }
    },
}
_C2C_EXAMPLES = {
    '被动回复': {'msg_type': 0, 'content': _TEST_TEXT, 'msg_id': '', 'msg_seq': 1},
    'Markdown': {'msg_type': 2, 'markdown': _MARKDOWN, 'msg_id': ''},
    'Markdown 校验图片': {'msg_type': 2, 'markdown': {**_MARKDOWN, 'force_verify_image_resource': True}, 'msg_id': ''},
    'Markdown + 回调按钮': {'msg_type': 2, 'markdown': _MARKDOWN, 'keyboard': _KEYBOARD, 'msg_id': ''},
    'Markdown 模板': {'msg_type': 2, 'markdown': {'custom_template_id': '', 'params': [{'key': '', 'values': ['']}]}, 'msg_id': ''},
    '富媒体': {'msg_type': 7, 'media': {'file_info': ''}, 'msg_id': ''},
    '图文卡片': {'msg_type': 8, 'card': _CARD, 'msg_id': ''},
    '订阅授权按钮': {'msg_type': 2, 'markdown': _MARKDOWN, 'keyboard': _SUBSCRIBE_KEYBOARD, 'msg_id': ''},
    '发送已授权订阅消息': {'msg_type': 0, 'content': _TEST_TEXT, 'subscribe_id': ''},
}
_GROUP_REPLY_NOTE = '群消息的 msg_id 在 60 分钟内有效，群内和私聊共用 5 次回复额度。机器人开发者为群主或管理员时上限为 50 次。'
_CHANNEL_FIELDS = {
    'msg_id': '',
    'event_id': '',
    'image': '',
    'embed': {'title': '', 'prompt': '', 'thumbnail': {'url': ''}, 'fields': [{'name': ''}]},
    'ark': {'template_id': 23, 'kv': [{'key': '', 'value': ''}]},
    'markdown': _MARKDOWN,
    'keyboard': _KEYBOARD,
    'message_reference': {'message_id': '', 'ignore_get_message_error': False},
}

endpoint(
    _MESSAGE,
    '发送群聊消息',
    'POST',
    '/v2/groups/{group_openid}/messages',
    body={'msg_type': 0, 'content': _TEST_TEXT},
    fields=_C2C_FIELDS,
    examples={**_C2C_EXAMPLES, '@全体成员': {'msg_type': 0, 'content': f'<qqbot-at-everyone /> {_TEST_TEXT}', 'msg_id': ''}},
    note='被动回复填 msg_id 或 event_id。' + _GROUP_REPLY_NOTE + ' @全体成员需有管理员权限，每群每天限 1 次。',
)
endpoint(
    _MESSAGE,
    '发送单聊消息',
    'POST',
    '/v2/users/{user_openid}/messages',
    body={'msg_type': 0, 'content': _TEST_TEXT},
    fields={**_C2C_FIELDS, 'is_wakeup': False, 'input_notify': {'input_type': 1, 'input_second': 5}},
    examples={
        **_C2C_EXAMPLES,
        '私聊回复群消息': {'msg_type': 0, 'content': '这是对你群消息的私聊回复。', 'msg_id': '', 'msg_seq': 1},
        '输入中状态': {'msg_type': 6, 'input_notify': {'input_type': 1, 'input_second': 5}, 'msg_id': ''},
    },
    note='被动回复填 msg_id 或 event_id。私聊回复群消息时，user_openid 填原发送者（须为机器人好友），msg_id 填群消息的 d.id。' + _GROUP_REPLY_NOTE,
)
endpoint(
    _MESSAGE,
    '发送子频道消息',
    'POST',
    '/channels/{channel_id}/messages',
    doc=_CHANNEL_MESSAGE + 'send.html',
    body={'content': _TEST_TEXT},
    fields=_CHANNEL_FIELDS,
    examples={'被动回复': {'content': _TEST_TEXT, 'msg_id': ''}, 'Markdown + 回调按钮': {'markdown': _MARKDOWN, 'keyboard': _KEYBOARD}},
    note='可切换到 multipart/form-data，通过 file_image 字段附加本地图片。',
)
endpoint(
    _MESSAGE, '创建频道私信会话', 'POST', '/users/@me/dms', doc=_CHANNEL_MESSAGE + 'dms.html#创建私信会话', body={'recipient_id': '', 'source_guild_id': ''}
)
endpoint(
    _MESSAGE,
    '发送频道私信',
    'POST',
    '/dms/{guild_id}/messages',
    doc=_CHANNEL_MESSAGE + 'dms.html#发送私信',
    body={'content': _TEST_TEXT},
    fields=_CHANNEL_FIELDS,
)
endpoint(
    _MESSAGE,
    '流式发送单聊消息',
    'POST',
    '/v2/users/{user_openid}/stream_messages',
    body={'input_mode': 'append', 'input_state': 1, 'index': 0, 'content_type': 'markdown', 'content_raw': _TEST_TEXT, 'msg_id': ''},
    fields={'event_id': '', 'stream_msg_id': '', 'msg_seq': 1, 'is_wakeup': False},
    note='首次调用从 index 0 开始，后续使用回包里的 stream_msg_id 并递增 index；结束分片使用 input_state 10。',
)
endpoint(
    _MESSAGE,
    '撤回群聊消息',
    'DELETE',
    '/v2/groups/{group_openid}/messages/{message_id}',
    note='限 2 分钟内的消息。撤回普通成员的消息需有管理员权限，message_id 填群消息事件中的完整 d.id。40064009 表示已被其他成员撤回，40064010 表示本机器人已撤回。',
)
endpoint(_MESSAGE, '撤回单聊消息', 'DELETE', '/v2/users/{user_openid}/messages/{message_id}')
endpoint(
    _MESSAGE,
    '编辑子频道消息（旧接口）',
    'PATCH',
    '/channels/{channel_id}/messages/{message_id}',
    doc=_GO_SDK + 'message.go',
    body={'content': _TEST_TEXT},
    fields=_CHANNEL_FIELDS,
)
endpoint(_MESSAGE, '撤回子频道消息', 'DELETE', '/channels/{channel_id}/messages/{message_id}', doc=_CHANNEL_MESSAGE + 'recall.html', query={'hidetip': 'false'})
endpoint(_MESSAGE, '撤回频道私信', 'DELETE', '/dms/{guild_id}/messages/{message_id}', doc=_CHANNEL_MESSAGE + 'dms.html#撤回私信', query={'hidetip': 'false'})
endpoint(_MESSAGE, '回应互动事件', 'PUT', '/interactions/{interaction_id}', body={'code': 0}, note='将收到的交互事件 d.id 填入路径。code 0 表示处理成功。')

for scope, segment, openid, target_id in (('群聊', 'groups', 'group_openid', 'group_id'), ('单聊', 'users', 'user_openid', 'user_id')):
    endpoint(
        _MEDIA,
        f'{scope}富媒体上传',
        'POST',
        f'/v2/{segment}/{{{openid}}}/files',
        body={'file_type': 1, 'url': '', 'srv_send_msg': False},
        fields={'upload_id': '', 'file_name': '', 'file_data': ''},
        examples={
            '分片合并': {'file_type': 1, 'upload_id': '', 'srv_send_msg': False},
            'Base64 直传': {'file_type': 1, 'file_name': '', 'file_data': '', 'srv_send_msg': False},
        },
        note='file_type 的 1–4 分别为图片、视频、语音、文件。返回的 file_info 可填入发送消息的 media 对象。',
    )
    endpoint(
        _MEDIA,
        f'{scope}分片上传准备',
        'POST',
        f'/v2/{segment}/{{{target_id}}}/upload_prepare',
        body={'file_type': 1, 'file_size': '', 'file_name': '', 'md5': '', 'sha1': '', 'md5_10m': ''},
        note='拿到预签名地址后，用上传客户端将每片 PUT 到返回的地址，再逐片通知 QQ。',
    )
    endpoint(
        _MEDIA,
        f'{scope}确认分片上传',
        'POST',
        f'/v2/{segment}/{{{target_id}}}/upload_part_finish',
        body={'upload_id': '', 'part_index': 0, 'block_size': '', 'md5': ''},
    )

_MATERIAL = 'server-inter/message/material-management.html'
endpoint(
    _MEDIA,
    '申请图片素材上传',
    'POST',
    '/v2/media-images/prepare',
    doc=_MATERIAL + '#申请图片上传',
    body={'file_name': '', 'file_size': 0, 'content_type': 'image/png', 'md5': '', 'sha1': ''},
    note='使用上传客户端向返回的预签名地址 PUT 图片，保存响应中的 ETag 供完成接口使用。',
)
endpoint(_MEDIA, '完成图片素材上传', 'POST', '/v2/media-images/complete', doc=_MATERIAL + '#完成图片上传', body={'upload_id': '', 'md5': ''})
endpoint(_MEDIA, '查询图片素材', 'GET', '/v2/media-images', doc=_MATERIAL + '#查询有效图片', query={'cursor': ''})
endpoint(_MEDIA, '删除图片素材', 'DELETE', '/v2/media-images/{image_id}/delete', doc=_MATERIAL + '#删除图片')

_G = '/v2/groups/{group_openid}'
_S = '/v2/groups/join_approval_strategy'
_INVITED = '平台标注为内邀接入，需使用已获授权的机器人。'
_WHITELIST = '文档列出了仅白名单机器人可用的权限错误 11253。'


def _group_event(event_type, name, **changes):
    data = {'timestamp': 1797206400, 'group_openid': 'GROUP_OPENID', 'op_member_openid': 'OPERATOR_OPENID'}
    return {
        'type': event_type,
        'name': name,
        'doc': _DOCS + f'autogen/event/{event_type.lower()}.html',
        'data': {**data, **changes},
    }


_GROUP_EVENTS = [
    _group_event(
        'GROUP_BOT_PROACTIVE_MSG_CHANGE',
        '机器人主动消息开关变更',
        bot_openid='BOT_OPENID',
        previous_allow_proactive_msg=True,
        allow_proactive_msg=False,
    ),
    _group_event(
        'GROUP_BOT_RECV_SCOPE_CHANGE',
        '机器人接收消息范围变更',
        bot_openid='BOT_OPENID',
        previous_recv_msg_setting='only_mention',
        recv_msg_setting='mention_and_context',
    ),
    _group_event(
        'GROUP_MEMBER_ROLE_CHANGE',
        '群成员角色变更',
        member_openid='BOT_OPENID',
        previous_member_role='member',
        member_role='admin',
        admin_permissions=[
            {'permission': 'remove_member', 'group_authorized': False},
            {'permission': 'recall_others_message', 'group_authorized': True},
            {'permission': 'at_all_members', 'group_authorized': True},
        ],
    ),
    _group_event(
        'GROUP_BOT_PERMISSION_CHANGE',
        '机器人管理员权限变更',
        bot_openid='BOT_OPENID',
        changes=[{'permission': 'remove_member', 'enabled': True}, {'permission': 'at_all_members', 'enabled': False}],
    ),
]
endpoint(
    _GROUP,
    '获取群基本信息',
    'GET',
    _G + '/info',
    access='白名单',
    note=_WHITELIST + '每个 AppID 每秒 30 次。owner_openid 和 owner_union_openid（如有）标识群主。绑定第三方应用时可用 union_group_openid 关联群。',
)
endpoint(
    _GROUP,
    '查询群公告列表',
    'GET',
    _G + '/announces',
    query={'cursor': '', 'limit': '10'},
    access='白名单',
    note=_WHITELIST
    + '每秒 30 次。首页留空 cursor，入群须知（instruction）仅在首页置于公告（announcement）之前。每页默认 10 条，最多 50 条，next_cursor 为空时已到末页。',
)
endpoint(
    _GROUP,
    '获取机器人群内状态',
    'GET',
    _G + '/bot_state',
    access='白名单',
    events=_GROUP_EVENTS,
    note=_WHITELIST
    + '每分钟 30 次。admin_permissions 中的 group_authorized 表示群主是否授权移除成员（remove_member）、撤回他人消息（recall_others_message）及 @全体成员（at_all_members）。',
)
endpoint(_GROUP, '获取群成员列表', 'GET', _G + '/members', query={'cursor': ''}, access='内邀', note=_INVITED)
endpoint(_GROUP, '获取群成员详情', 'GET', _G + '/members/{member_openid}', access='内邀', note=_INVITED)
endpoint(
    _GROUP,
    '批量移除群成员',
    'POST',
    _G + '/batch_remove_members',
    body={'member_openids': ['']},
    access='需开通',
    note='开发者管理端和目标群都须开启移除成员权限，单次最多 20 人。',
)
endpoint(_GROUP, '查询入群申请', 'GET', _G + '/join_request_list', query={'cursor': '', 'limit': '20'})
endpoint(
    _GROUP,
    '审批入群申请',
    'POST',
    _G + '/approval_join_request/{member_openid}',
    body={'op': 'approve'},
    fields={'join_request_id': '', 'reject_reason': '', 'add_to_member_blacklist': False},
    examples={'拒绝申请': {'op': 'decline', 'join_request_id': '', 'reject_reason': '', 'add_to_member_blacklist': False}},
)
endpoint(_GROUP, '查询群黑名单', 'GET', _G + '/member_blacklist', query={'cursor': '', 'limit': '20'}, access='内邀', note=_INVITED)
endpoint(_GROUP, '修改群黑名单', 'POST', _G + '/member_blacklist', body={'op': 'add', 'member_openids': ['']}, access='内邀', note=_INVITED)
endpoint(_GROUP, '查询群内禁言设置', 'GET', _G + '/restrict_chat_setting')
endpoint(
    _GROUP,
    '设置成员禁言',
    'POST',
    _G + '/restrict_chat_setting',
    body={'members': [{'op': 'add', 'member_openid': '', 'mute_expire_at': ''}]},
    examples={'解除禁言': {'members': [{'op': 'del', 'member_openid': '', 'mute_expire_at': ''}]}},
)
endpoint(_GROUP, '查询入群自动审批策略', 'GET', _S, query={'cursor': '', 'limit': '20'})
endpoint(_GROUP, '创建入群自动审批策略', 'POST', _S, body={'group_openids': [''], 'is_enable': 'on'}, fields={'group_ids': [], 'expire_at': '', 'remark': ''})
endpoint(
    _GROUP,
    '修改入群自动审批策略',
    'PATCH',
    _S + '/{strategy_id}',
    body={'is_enable': 'off'},
    fields={'expire_at': '', 'group_action': {'op': 'add', 'group_openids': ['']}, 'remark': ''},
)
endpoint(_GROUP, '删除入群自动审批策略', 'DELETE', _S + '/{strategy_id}')
endpoint(_GROUP, '执行入群自动审批策略', 'POST', _S + '/{strategy_id}/execute')
endpoint(_GROUP, '更新入群策略白名单', 'POST', _S + '/{strategy_id}/whitelist_users', body={'op': 'add', 'whitelist_users': ['']})

_MENU_ITEM = {'name': '测试', 'type': 'send_message', 'send_message': '帮助'}
_PANEL_BODY = {'items': [{'name': '帮助', 'desc': '查看帮助', 'type': 'command', 'only_admin': False}], 'remark': ''}
endpoint(_PANEL, '查询全局自定义菜单', 'GET', '/v2/menu')
endpoint(
    _PANEL,
    '修改全局自定义菜单',
    'PUT',
    '/v2/menu',
    body={'menu': {'items': [_MENU_ITEM]}},
    examples={
        '多级菜单': {'menu': {'items': [{'name': '更多', 'type': 'menu', 'sub_menu_items': [_MENU_ITEM]}]}},
        '开关菜单': {'menu': {'items': [{'name': '开关', 'type': 'switch', 'switch': {'switch_id': '', 'default': False}}]}},
        '链接菜单': {'menu': {'items': [{'name': '打开链接', 'type': 'link', 'link': ''}]}},
    },
)
endpoint(_PANEL, '查询指令面板列表', 'GET', '/v2/panels', query={'scope': 'c2c', 'cursor': '', 'limit': '20'})
endpoint(
    _PANEL,
    '创建指令面板',
    'POST',
    '/v2/panels',
    body={'scope': 'c2c', 'target_type': 'all', 'panel': _PANEL_BODY},
    fields={'user_openids': [''], 'group_openids': ['']},
)
endpoint(_PANEL, '查询指令面板详情', 'GET', '/v2/panels/{panel_id}')
endpoint(_PANEL, '修改指令面板', 'PUT', '/v2/panels/{panel_id}', body={'panel': _PANEL_BODY})
endpoint(_PANEL, '修改指令面板关联对象', 'PUT', '/v2/panels/{panel_id}/target', body={'op': 'add', 'user_openids': ['']}, fields={'group_openids': ['']})
endpoint(_PANEL, '删除指令面板', 'DELETE', '/v2/panels/{panel_id}')

_GUILD = '/guilds/{guild_id}'
_CH = '/channels/{channel_id}'
endpoint(_CHANNEL, '获取频道列表', 'GET', '/users/@me/guilds', query={'before': '', 'after': '', 'limit': '20'})
endpoint(_CHANNEL, '获取频道详情', 'GET', _GUILD)
endpoint(_CHANNEL, '获取子频道列表', 'GET', _GUILD + '/channels')
endpoint(_CHANNEL, '获取子频道详情', 'GET', _CH)
endpoint(
    _CHANNEL,
    '创建子频道',
    'POST',
    _GUILD + '/channels',
    body={'name': '', 'type': 0, 'sub_type': 0},
    fields={
        'position': 2,
        'parent_id': '',
        'private_type': 0,
        'private_user_ids': [''],
        'speak_permission': 0,
        'application_id': '',
    },
)
endpoint(_CHANNEL, '修改子频道', 'PATCH', _CH, body={'name': ''}, fields={'position': 2, 'parent_id': '', 'private_type': 0, 'speak_permission': 0})
endpoint(_CHANNEL, '删除子频道', 'DELETE', _CH)
endpoint(_CHANNEL, '获取子频道在线人数', 'GET', _CH + '/online_nums', doc=_CHANNEL_DOC + 'role/get_online_nums.html')
endpoint(_CHANNEL, '查询语音子频道成员', 'GET', _CH + '/voice/members', doc=_GO_SDK + 'channels.go')
endpoint(_CHANNEL, '获取频道消息设置', 'GET', _GUILD + '/message/setting', doc=_CHANNEL_DOC + 'speak/setting/message_setting.html')
endpoint(_CHANNEL, '发送子频道设置引导（旧接口）', 'POST', _CH + '/settingguide', doc=_GO_SDK + 'message.go', body={'content': ''})
endpoint(
    _CHANNEL,
    '发送频道私信设置引导（旧接口）',
    'POST',
    '/dms/{guild_id}/settingguide',
    doc=_GO_SDK + 'direct_message.go',
    body={'setting_guide': {'guild_id': ''}},
    note='路由填写私信会话 ID，setting_guide.guild_id 填写引导用户跳转到的频道 ID。',
)
endpoint(_CHANNEL, '获取子频道消息详情', 'GET', _CH + '/messages/{message_id}', doc=_SDK_DOCS + 'message/get_message.md')
endpoint(
    _CHANNEL,
    '获取子频道历史消息',
    'GET',
    _CH + '/messages',
    doc='https://github.com/tencent-connect/bot-docs/blob/main/docs/develop/gosdk/api/message/get_messages.md',
    query={'around': '', 'before': '', 'after': '', 'limit': '20'},
)

_ROLE_DOC = _CHANNEL_DOC + 'role-group/'
_MEMBER_DOC = _CHANNEL_DOC + 'role/member/'
_MEMBERS = _GUILD + '/members'
_ROLES = _GUILD + '/roles'
_ROLE_BODY = {'name': '', 'color': 4278190335, 'hoist': 0}
endpoint(_MEMBER, '获取频道成员列表', 'GET', _MEMBERS, doc=_MEMBER_DOC + 'get_members.html', query={'after': '', 'limit': '20'})
endpoint(_MEMBER, '获取频道成员详情', 'GET', _MEMBERS + '/{user_id}', doc=_MEMBER_DOC + 'get_member.html')
endpoint(
    _MEMBER,
    '移除频道成员',
    'DELETE',
    _MEMBERS + '/{user_id}',
    doc=_MEMBER_DOC + 'delete_member.html',
    body={'add_blacklist': False, 'delete_history_msg_days': 0},
)
endpoint(_MEMBER, '查询频道身份组', 'GET', _ROLES, doc=_ROLE_DOC + 'get_guild_roles.html')
endpoint(_MEMBER, '创建频道身份组', 'POST', _ROLES, doc=_ROLE_DOC + 'post_guild_role.html', body=_ROLE_BODY)
endpoint(
    _MEMBER,
    '修改频道身份组',
    'PATCH',
    _ROLES + '/{role_id}',
    doc=_ROLE_DOC + 'patch_guild_role.html',
    body={'name': ''},
    fields={'color': 4278190335, 'hoist': 0},
)
endpoint(_MEMBER, '删除频道身份组', 'DELETE', _ROLES + '/{role_id}', doc=_ROLE_DOC + 'delete_guild_role.html')
endpoint(
    _MEMBER, '获取身份组成员列表', 'GET', _ROLES + '/{role_id}/members', doc=_MEMBER_DOC + 'get_role_members.html', query={'start_index': '', 'limit': '20'}
)
endpoint(
    _MEMBER,
    '为成员添加身份组',
    'PUT',
    _MEMBERS + '/{user_id}/roles/{role_id}',
    doc=_ROLE_DOC + 'put_guild_member_role.html',
    body={},
    fields={'channel': {'id': ''}},
)
endpoint(
    _MEMBER,
    '移除成员的身份组',
    'DELETE',
    _MEMBERS + '/{user_id}/roles/{role_id}',
    doc=_ROLE_DOC + 'delete_guild_member_role.html',
    body={},
    fields={'channel': {'id': ''}},
)
for path, suffix, subject in (('members/{user_id}', 'channel_permissions', '用户'), ('roles/{role_id}', 'channel_roles_permissions', '身份组')):
    route = f'{_CH}/{path}/permissions'
    endpoint(_MEMBER, f'查询子频道{subject}权限', 'GET', route, doc=f'{_ROLE_DOC}channel_permissions/get_{suffix}.html')
    endpoint(_MEMBER, f'修改子频道{subject}权限', 'PUT', route, doc=f'{_ROLE_DOC}channel_permissions/put_{suffix}.html', body={'add': '', 'remove': ''})
endpoint(_MEMBER, '查询频道 API 权限', 'GET', _GUILD + '/api_permission', doc=_CHANNEL_DOC + 'api_permissions/get_guild_api_permission.html')
endpoint(
    _MEMBER,
    '请求频道 API 授权',
    'POST',
    _GUILD + '/api_permission/demand',
    doc=_CHANNEL_DOC + 'api_permissions/post_api_permission_demand.html',
    body={'channel_id': '', 'api_identify': {'path': '', 'method': 'GET'}, 'desc': ''},
)
endpoint(
    _MEMBER,
    '频道全员或批量成员禁言',
    'PATCH',
    _GUILD + '/mute',
    doc=_CHANNEL_DOC + 'speak/patch_guild_mute.html',
    body={'mute_seconds': '60'},
    fields={'mute_end_timestamp': '', 'user_ids': ['']},
    examples={'批量禁言': {'mute_seconds': '60', 'user_ids': ['']}, '解除禁言': {'mute_end_timestamp': '0'}},
    note='全员和批量成员共用路由。传入 user_ids 仅操作指定成员。',
)
endpoint(
    _MEMBER,
    '频道指定成员禁言',
    'PATCH',
    _MEMBERS + '/{user_id}/mute',
    doc=_CHANNEL_DOC + 'speak/patch_guild_member_mute.html',
    body={'mute_seconds': '60'},
    fields={'mute_end_timestamp': ''},
)

_CONTENT_DOC = _CHANNEL_DOC + 'content/'
endpoint(
    _CONTENT,
    '创建频道公告',
    'POST',
    _GUILD + '/announces',
    doc=_CONTENT_DOC + 'announces/post_guild_announces.html',
    body={'channel_id': '', 'message_id': ''},
    fields={'announces_type': 0, 'recommend_channels': [{'channel_id': '', 'introduce': ''}]},
)
endpoint(_CONTENT, '删除频道公告', 'DELETE', _GUILD + '/announces/{message_id}', doc=_CONTENT_DOC + 'announces/delete_guild_announces.html')
endpoint(_CONTENT, '创建子频道公告（已废弃）', 'POST', _CH + '/announces', doc=_CONTENT_DOC + 'announces/post_channel_announces.html', body={'message_id': ''})
endpoint(_CONTENT, '删除子频道公告（旧接口）', 'DELETE', _CH + '/announces/{message_id}', doc=_CONTENT_DOC + 'announces/delete_channel_announces.html')
endpoint(_CONTENT, '置顶精华消息', 'PUT', _CH + '/pins/{message_id}', doc=_CONTENT_DOC + 'pins/put_pins_message.html')
endpoint(_CONTENT, '移除精华消息', 'DELETE', _CH + '/pins/{message_id}', doc=_CONTENT_DOC + 'pins/delete_pins_message.html')
endpoint(_CONTENT, '查询精华消息', 'GET', _CH + '/pins', doc=_CONTENT_DOC + 'pins/get_pins_message.html')
endpoint(_CONTENT, '获取日程列表', 'GET', _CH + '/schedules', doc=_CONTENT_DOC + 'schedule/get_schedules.html', query={'since': ''})
endpoint(_CONTENT, '获取日程详情', 'GET', _CH + '/schedules/{schedule_id}', doc=_CONTENT_DOC + 'schedule/get_schedule.html')
_SCHEDULE = {'schedule': {'name': '', 'description': '', 'start_timestamp': '', 'end_timestamp': '', 'jump_channel_id': '', 'remind_type': '0'}}
endpoint(_CONTENT, '创建日程', 'POST', _CH + '/schedules', doc=_CONTENT_DOC + 'schedule/post_schedule.html', body=_SCHEDULE)
endpoint(_CONTENT, '修改日程', 'PATCH', _CH + '/schedules/{schedule_id}', doc=_CONTENT_DOC + 'schedule/patch_schedule.html', body=_SCHEDULE)
endpoint(_CONTENT, '删除日程', 'DELETE', _CH + '/schedules/{schedule_id}', doc=_CONTENT_DOC + 'schedule/delete_schedule.html')
endpoint(_CONTENT, '获取帖子列表', 'GET', _CH + '/threads', doc=_CONTENT_DOC + 'forum/get_threads_list.html')
endpoint(_CONTENT, '获取帖子详情', 'GET', _CH + '/threads/{thread_id}', doc=_CONTENT_DOC + 'forum/get_thread.html')
endpoint(_CONTENT, '发表帖子', 'PUT', _CH + '/threads', doc=_CONTENT_DOC + 'forum/put_thread.html', body={'title': '', 'content': '', 'format': 1})
endpoint(_CONTENT, '删除帖子', 'DELETE', _CH + '/threads/{thread_id}', doc=_CONTENT_DOC + 'forum/delete_thread.html')
endpoint(_CONTENT, '控制频道音频', 'POST', _CH + '/audio', doc=_CONTENT_DOC + 'audio/audio_control.html', body={'audio_url': '', 'text': '', 'status': 0})
endpoint(_CONTENT, '机器人上麦', 'PUT', _CH + '/mic', doc=_CONTENT_DOC + 'audio/put_mic.html')
endpoint(_CONTENT, '机器人下麦', 'DELETE', _CH + '/mic', doc=_CONTENT_DOC + 'audio/delete_mic.html')
_EMOJI = _CH + '/messages/{message_id}/reactions/{emoji_type}/{emoji_id}'
endpoint(_CONTENT, '添加消息表情表态', 'PUT', _EMOJI, doc=_SDK_DOCS + 'reaction/post_reaction.md')
endpoint(_CONTENT, '移除消息表情表态', 'DELETE', _EMOJI, doc=_SDK_DOCS + 'reaction/delete_reaction.md')
endpoint(_CONTENT, '获取表态成员列表', 'GET', _EMOJI, doc=_SDK_DOCS + 'reaction/get_reaction_users.md', query={'cookie': '', 'limit': '20'})

endpoint(
    _ACCESS,
    '获取访问凭证',
    'POST',
    '/app/getAppAccessToken',
    doc='dev-prepare/access-token.html',
    body={'appId': '', 'clientSecret': ''},
    note='选择机器人后可留空使用其配置；实际凭证在响应视图中脱敏。',
)
endpoint(_ACCESS, '获取通用 WebSocket 接入点', 'GET', '/gateway')
endpoint(
    _ACCESS,
    '获取分片 WebSocket 接入点（旧接口）',
    'GET',
    '/gateway/bot',
    doc='https://github.com/tencent-connect/bot-docs/blob/main/docs/develop/api-v2/openapi/wss/shard_url_get.md',
)
endpoint(_ACCESS, '获取机器人详情', 'GET', '/users/@me')
endpoint(
    _ACCESS,
    '获取用户基本信息',
    'GET',
    '/v2/users/{user_openid}/info',
    note='每秒 10 次。返回用户名、头像和主动消息开关 allow_proactive_msg，绑定第三方应用后可返回 union_openid。40184001 表示用户与机器人没有好友关系。',
)
endpoint(_ACCESS, '生成机器人分享链接', 'POST', '/v2/generate_url_link', body={'callback_data': ''})

_WEBHOOK_SESSIONS = '/gateway/webhook/sessions'
_WEBHOOK_DOC = _GO_SDK + 'webhook.go'
_WEBHOOK_NOTE = '官方 Go SDK 的历史接口。当前 Webhook 通过开放平台设置事件订阅和回调地址。'
endpoint(_ACCESS, '列出 Webhook 会话（已废弃）', 'GET', _WEBHOOK_SESSIONS, doc=_WEBHOOK_DOC, note=_WEBHOOK_NOTE)
endpoint(
    _ACCESS,
    '创建 Webhook 会话（已废弃）',
    'POST',
    _WEBHOOK_SESSIONS,
    doc=_WEBHOOK_DOC,
    body={'intents': 0, 'shards': [0, 1], 'callback_url': ''},
    note=_WEBHOOK_NOTE,
)
endpoint(_ACCESS, '检查 Webhook 会话（已废弃）', 'PATCH', _WEBHOOK_SESSIONS, doc=_WEBHOOK_DOC, query={'action': 'check'}, note=_WEBHOOK_NOTE)
endpoint(_ACCESS, '移除 Webhook 会话（已废弃）', 'DELETE', _WEBHOOK_SESSIONS + '/{session_id}', doc=_WEBHOOK_DOC, note=_WEBHOOK_NOTE)
