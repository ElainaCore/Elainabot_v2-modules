"""Action 命令模块 — Command 模式

每个 OneBot 11 API action 对应一个独立文件中的命令类。

重导出:
  - SendMessageAction: send_msg / send_group_msg / send_private_msg
  - DeleteMessageAction: delete_msg
  - GetLoginInfoAction: get_login_info
  - GetGroupInfoAction: get_group_info
  - GetGroupMessageHistoryAction: get_group_msg_history
  - GetGroupListAction: get_group_list
  - GetFriendListAction: get_friend_list
  - GetStrangerInfoAction: get_stranger_info
  - GetGroupMemberInfoAction: get_group_member_info
  - GetGroupMemberListAction: get_group_member_list
  - GetStatusAction: get_status
  - GetVersionInfoAction: get_version_info
  - CanSendImageAction: can_send_image
  - CanSendRecordAction: can_send_record
  - SetGroupAddRequestAction: set_group_add_request
  - SetGroupBanAction: set_group_ban
"""

from ..actions.can_send_image import CanSendImageAction
from ..actions.can_send_record import CanSendRecordAction
from ..actions.delete_msg import DeleteMessageAction
from ..actions.get_friend_list import GetFriendListAction
from ..actions.get_group_info import GetGroupInfoAction
from ..actions.get_group_list import GetGroupListAction
from ..actions.get_group_member_info import (
    GetGroupMemberInfoAction,
)
from ..actions.get_group_member_list import (
    GetGroupMemberListAction,
)
from ..actions.get_group_msg_history import (
    GetGroupMessageHistoryAction,
)
from ..actions.get_login_info import GetLoginInfoAction
from ..actions.get_status import GetStatusAction
from ..actions.get_stranger_info import GetStrangerInfoAction
from ..actions.get_version_info import GetVersionInfoAction
from ..actions.send_message import SendMessageAction
from ..actions.set_group_add_request import SetGroupAddRequestAction
from ..actions.set_group_ban import SetGroupBanAction

__all__ = [
    'CanSendImageAction',
    'CanSendRecordAction',
    'DeleteMessageAction',
    'GetFriendListAction',
    'GetGroupInfoAction',
    'GetGroupMessageHistoryAction',
    'GetGroupListAction',
    'GetGroupMemberInfoAction',
    'GetGroupMemberListAction',
    'GetLoginInfoAction',
    'GetStatusAction',
    'GetStrangerInfoAction',
    'GetVersionInfoAction',
    'SendMessageAction',
    'SetGroupAddRequestAction',
    'SetGroupBanAction',
]
