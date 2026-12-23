---
name: bot-diagnostics
description: 排查机器人离线、无法回复或非艾特消息被忽略，按要求调整单个机器人的开关。
metadata:
  title: 机器人连接与配置
  read_only_description: 核对机器人连接状态、收发统计和配置开关，定位无法回复的环节。
  tools: list_bots get_robot_info get_bot_settings get_bot_statistics recent_logs set_bot_enabled set_bot_setting
  workflow: workflows/no-reply.yaml
  resources:
    resources/signals.md: 连接、日志与开关的判读表
---

通过 `list_bots` 以字符串 appid 锁定目标，区分 enabled、running 和 connection_status。已配置但未启动时先核实开关，连接成功后再调用 `get_robot_info`。
1. 对照 `get_bot_statistics` 的收发量和 pending，按需用 `recent_logs` 查询 log_type=message 并传 appid，观察 direction。
2. 用 `get_bot_settings` 核对 maintenance.enabled、non_at_message.enabled、忽略规则和 message 选项。记录原值。
3. 用户要求更改时，`set_bot_setting` 一次仅传一个已返回的 key 和布尔 value。启停用 `set_bot_enabled`。同步异常也可能已保存，先重新查询开关与连接状态。

在 WebSocket 中用 subscribe_events 订阅指定机器人的事件类型，params 传 appid。完成诊断后用 unsubscribe 取消。
