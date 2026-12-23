---
name: framework-health
description: 检查 ElainaBot 在线状态、资源占用、依赖和错误时间线，定位异常组件。
metadata:
  title: 框架巡检
  tools: framework_status framework_metrics framework_dependencies framework_version list_web_pages framework_logs recent_logs panel_login_statistics
  workflow: workflows/incident.yaml
  resources:
    examples/errors.json: 读取第一页错误元数据
    templates/incident.md: 带证据范围的巡检记录
---

仅询问框架概况时，调用一次 `framework_status`，报告机器人、插件、指令和运行模块数量后结束。问及系统资源时再补一次 `framework_metrics`。注册数量不能证明每个机器人都在线。用户未要求诊断时，不查日志、源码或依赖，不执行测试或变更。
- 性能问题用 `framework_metrics` 读取线程数和内存，`memory_bytes` 除以 1048576 得到 MiB。只有一次采样时避免断言持续增长。
- 加载问题对照 `framework_version`、`framework_dependencies` 和 `list_web_pages`。面板未注册时说明缺少哪项证据。
- 异常排查先用 `recent_logs`，传 `log_type=error` 且省略 appid。需要追溯时用 `framework_logs`，按 page 和 size 翻页，按时间、模块、等级归纳。这里只提供元数据，不能据此编造堆栈或错误正文。
- 只有排查后台登录量时才读 `panel_login_statistics`，汇总数字无法识别具体访客。

需要持续查看框架日志时，WebSocket 客户端可订阅 subscribe_logs。只请求一次巡检时无需保持订阅。
