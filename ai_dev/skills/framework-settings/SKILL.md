---
name: framework-settings
description: 读取、预览或批量修改框架名称、标题、图标、主题、统计调度和日志选项。
metadata:
  title: 框架设置
  read_only_description: 查询框架标题、主题、统计调度和日志选项，查看可用字段与取值范围。
  tools: get_framework_settings set_framework_setting update_framework_settings
  workflow: workflows/schedule.yaml
  resources:
    examples/schedule.json: 预览每天 03:30 调度，先替换 revision
---

先用 get_framework_settings 读取 settings、limits、protected 和 revision。只查询时直接报告结果。请勿尝试修改受保护字段，或在标题等配置中传入凭据和环境变量。

用户要求修改时，优先将同一次变更放进 update_framework_settings。使用刚读取的 revision，changes 仅传需要修改的键，保持原类型。单项变更也可用 set_framework_setting 传 key、value 和 revision。调整统计调度可参考 `examples/schedule.json`，替换示例版本和时间。preview 为 true 时只预览，去掉后才会保存。

调度按服务器时间。logging.retention_days 为天数，0 为永久，缩短保留期会影响历史查询。web.theme_gradient 可使用 linear-gradient(135deg, #5865f2, #7289da)。web.favicon_url 使用站内绝对路径或无参数的 HTTPS 地址。自动更新和依赖安装另见 framework-automation。

核对 saved、changes 和 backup，回读已保存的值，按 restart_required 说明生效条件。不可擅自重启。版本冲突或超时后先回读，避免重复写入。
