---
name: module-management
description: 检查模块运行开关、持久化开关与面板注册，按要求启停或重载模块。
metadata:
  title: 模块管理
  read_only_description: 核对模块运行与持久化开关、面板注册和错误记录。
  tools: list_modules list_web_pages framework_logs set_module_enabled reload_module
  workflow: workflows/missing-page.yaml
  resources:
    resources/switches.md: 判断运行开关与持久化开关的差异
---

用 `list_modules` 将展示名映射到 name，分别记录 enabled 和 persist_enabled。两者不一致时要说明当前行为和重启后配置的差异。用 `list_web_pages` 核对预期面板。
用户指定启停时使用 `set_module_enabled`。只有已启用的模块才可用 `reload_module`。AI 开发模块自身需由管理员在面板管理。
操作后再次查询两个开关，必要时用 `framework_logs` 按 log_type=error 核对错误时间。若运行状态已变化而保存失败，要分别报告。
