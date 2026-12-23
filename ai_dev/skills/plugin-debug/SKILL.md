---
name: plugin-debug
description: 排查插件未加载、指令不响应和机器人绑定问题，按要求启停、重载或调整绑定。
metadata:
  title: 插件与指令排查
  read_only_description: 排查插件加载、处理器注册和机器人绑定问题。
  tools: list_plugins list_bots get_plugin_details list_handlers list_plugin_config_files get_plugin_bot_bindings framework_logs set_plugin_enabled set_plugin_file_enabled reload_plugin set_plugin_bot_binding
  workflow: workflows/command.yaml
  resources:
    templates/command.md: 区分加载、匹配和绑定问题的排查记录
---

用 `list_plugins` 检查 loaded、enabled，再按准确目录名调用 `get_plugin_details`。核对 entry 和 files，每次最多列出 200 个文件。`list_plugin_config_files` 只列文件名。需要查看或修改配置时，使用 plugin-settings 指南和对应的配置工具。
- 指令缺失时用 `list_handlers` 核对注册结果，用 `get_plugin_bot_bindings` 对照 `list_bots` 返回的 appid。查加载错误用 `framework_logs`，传 log_type=error。
- 仅在要求修改时使用 `set_plugin_enabled` 或 `set_plugin_file_enabled`。file 使用返回的相对路径，切换入口文件会影响整个插件。`reload_plugin` 只适用于已启用插件。
- `set_plugin_bot_binding` 的 appids 替换整个目录绑定，空数组清除绑定。保留无关机器人，修改后回读绑定及指令。该接入只提供运行管理，不能编辑源码。

WebSocket 支持 watch_plugin 和 watch_errors。前者的 params.name 为插件目录名，后者返回全局错误摘要。完成排查后取消订阅。
