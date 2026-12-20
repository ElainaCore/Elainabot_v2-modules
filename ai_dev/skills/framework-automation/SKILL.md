---
name: framework-automation
description: 单独管理框架自动更新、检查间隔和依赖自动安装开关。
metadata:
  title: 框架自动更新与依赖
  tools: get_framework_automation update_framework_automation
---

先用 get_framework_automation 读取 settings、limits 和 revision。auto_update.enabled 控制自动更新，auto_update.interval_seconds 为检查间隔（秒），pip.auto_install 控制框架和扩展的依赖自动安装。

开启自动更新可能导致后续安装和重启。只有用户明确要求改变策略时才用 update_framework_automation，不要把一次更新当作开启自动更新的授权。以下示例仅预览修改检查间隔。

```json
{"revision":"读取返回的版本摘要","changes":{"auto_update.interval_seconds":1800},"preview":true}
```

正式保存时去掉 preview，保持无关开关原值。保存后回读配置，说明后续检查或依赖处理时生效。此工具不会立即执行升级。若遇版本冲突或超时，先核对现状。
