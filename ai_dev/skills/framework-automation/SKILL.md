---
name: framework-automation
description: 单独管理框架自动更新、检查间隔和依赖自动安装开关。
metadata:
  title: 框架自动更新与依赖
  read_only_description: 读取自动更新开关、检查间隔和依赖安装策略。
  tools: get_framework_automation update_framework_automation
  workflow: workflows/interval.yaml
  resources:
    examples/interval.json: 预览每半小时检查一次，先替换 revision
---

先用 get_framework_automation 读取 settings、limits 和 revision。auto_update.enabled 控制自动更新，auto_update.interval_seconds 为检查间隔（秒），pip.auto_install 控制框架和扩展的依赖自动安装。

开启自动更新可能导致后续安装和重启。只有用户明确要求改变策略时才用 update_framework_automation，不要把一次更新当作开启自动更新的授权。调整检查间隔可参考 `examples/interval.json`，替换示例版本后按目标秒数预览。

正式保存时去掉 preview，保持无关开关原值。保存后回读配置，说明后续检查或依赖处理时生效。此工具不会立即执行升级。若遇版本冲突或超时，先核对现状。
