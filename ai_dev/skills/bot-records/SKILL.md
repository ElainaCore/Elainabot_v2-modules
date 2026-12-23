---
name: bot-records
description: 分页查找用户、好友、群与成员记录，按确切主键处理单条资料清理。
metadata:
  title: 机器人资料表
  read_only_description: 分页查询用户、好友、群和成员资料，按主键核对目标记录。
  tools: list_bots list_bot_data_tables query_bot_data delete_bot_data_row
  workflow: workflows/member.yaml
  resources:
    examples/member.json: 按群和用户查资料的只读请求，替换三个示例 ID
---

先用 `list_bots` 取 appid，再用 `list_bot_data_tables` 确认表与可见字段。调用 `query_bot_data` 时 lookup 精确匹配首列，search 针对可搜索字段做子串匹配。按 has_more 翻页，避免输出无关记录。
只有明确要求删除时才用 `delete_bot_data_row`。先精确查询核对目标，group_members 的 lookup 是 group_id，另需 member_id 指定 user_id。其他表只传 lookup。删除针对本地资料，不代表 QQ 平台成员关系变化。执行一次后以同一主键重新查询。
