---
name: group-management
description: 查询群成员、角色和备注，管理群资料同步，按明确目标执行禁言。
metadata:
  title: 群资料与管理
  read_only_description: 查询群备注、已记录成员、角色权限和资料刷新状态。
  tools: list_bots list_chats get_group_remark set_group_remark refresh_group_info get_group_refresh_status set_group_refresh_enabled get_group_roles list_user_groups list_group_members mute_group_member
  workflow: workflows/member-role.yaml
  resources:
    examples/roles.json: 只查询指定成员的角色，替换示例 ID
---

用 `list_bots` 和 `list_chats` 的 chat_type=group 确认 appid 与 group_id。群号不能代替群 OpenID。用 `list_group_members` 查询已记录成员，已知 user_id 时可用 `list_user_groups` 核对归属。
- 改备注前先读 `get_group_remark`，调用 `set_group_remark` 时保留未要求更改的字段。remark 和 group_qq 同时为空会清除备注。
- 单群同步用 `refresh_group_info`。全局自动刷新用 `get_group_refresh_status` 检查，只有明确要求改变全局策略时才用 `set_group_refresh_enabled`。
- 禁言前用 `get_group_roles` 复核机器人权限和目标 user_id。用户明确成员和时长后才调用 `mute_group_member`，minutes 范围 1 到 43200。不要按昵称猜人。
