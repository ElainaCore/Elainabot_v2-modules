| 目的 | 取值和位置 |
| --- | --- |
| 定位一条历史消息 | 在同一 appid、chat_type、chat_id 下使用 message_id，已知日期时传 date |
| 回复最新收到的消息 | 页面首次查询返回的 last_msg_id 非空且对象正确时，传到发送参数 message_id |
| 回复事件 | 使用有效 event_id，不同时发送 message_id |
| 引用内容 | 将同一会话可引用的 QQ 消息 ID 或 REFIDX_ 引用 ID 传给 quote_message_id |
| 撤回已发消息 | 使用平台返回的 QQ 消息 ID。区分 recalled 和 history_updated |

本地行号 id 不能替代平台消息标识。超时后若记录仍在写入，暂时无法确认发送结果。
