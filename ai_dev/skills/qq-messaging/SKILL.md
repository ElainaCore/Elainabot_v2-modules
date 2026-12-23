---
name: qq-messaging
description: 向指定群聊或私聊发送、回复、引用消息，或撤回已明确定位的 QQ 消息。
metadata:
  title: QQ 发送与撤回
  read_only_description: 核对收件会话、原消息与撤回状态。只读时无法发送或撤回。
  tools: list_bots list_chats get_chat_history get_qq_message send_qq_message send_qq_image send_qq_attachment recall_qq_message
  workflow: workflows/reply.yaml
  resources:
    resources/message-ids.md: 区分回复、引用和撤回使用的标识
---

从 `list_bots` 确认 appid，用 `list_chats` 确认目标 OpenID。查询和撤回用 chat_type=group 或 user、chat_id。发送用 target_type=group 或 private、target_id。核对用户指定的收件人和内容再执行。
- 文本和 Markdown 用 `send_qq_message`，text 最多 2000 字符。图片用 `send_qq_image` 的 image，视频、语音、文件用 `send_qq_attachment` 的 content，均为标准 base64，每份原始内容最多 512 KiB。
- 回复时 message_id 和 event_id 二选一。`get_chat_history` 首次查询的 last_msg_id 可用于回复。引用用同会话的 quote_message_id，可填可引用消息的 QQ ID 或 REFIDX_ 引用 ID。
- 记录发送结果中的 message_id。撤回前用 `get_qq_message` 确认目标，`recall_qq_message` 要用 QQ 消息 ID。区分平台结果与本地 history_updated。超时先查历史，避免重复发送。
