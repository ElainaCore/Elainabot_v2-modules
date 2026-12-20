---
name: framework-settings
description: 读取、预览或批量修改框架名称、标题、图标、主题、统计调度和日志选项。
metadata:
  title: 框架设置
  tools: get_framework_settings set_framework_setting update_framework_settings
---

先用 get_framework_settings 读取 settings、limits、protected 和 revision。只查询时直接报告结果。请勿尝试修改受保护字段，或在标题等配置中传入凭据和环境变量。

用户要求修改时，优先将同一次变更放进 update_framework_settings。使用刚读取的 revision，changes 仅传需要修改的键，保持原类型。单项变更也可用 set_framework_setting 传 key、value 和 revision。以下示例只预览，去掉 preview 后才会保存。

```json
{"revision":"读取返回的版本摘要","changes":{"statistics.schedule_hour":3,"statistics.schedule_minute":30},"preview":true}
```

调度按服务器时间。logging.retention_days 为天数，0 为永久，缩短保留期会影响历史查询。web.theme_gradient 可使用 linear-gradient(135deg, #5865f2, #7289da)。web.favicon_url 使用站内绝对路径或无参数的 HTTPS 地址。自动更新和依赖安装另见 framework-automation。

核对 saved、changes 和 backup，回读已保存的值，按 restart_required 说明生效条件。不可擅自重启。版本冲突或超时后先回读，避免重复写入。
