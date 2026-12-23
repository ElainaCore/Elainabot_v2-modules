---
name: qq-menu
description: 检查、备份或调整 QQ 全局菜单和指令面板，包括关联对象和批量变更。
metadata:
  title: QQ 菜单与指令面板
  read_only_description: 查询并导出全局菜单、指令面板和关联对象。
  tools: list_bots get_qq_menu set_qq_menu list_qq_panels create_qq_panel get_qq_panel update_qq_panel delete_qq_panel update_qq_panel_targets export_qq_menu_panels import_qq_menu_panels save_qq_panel_changes
  workflow: workflows/panel-targets.yaml
  resources:
    examples/group-panels.json: 首批群聊面板的只读查询，替换 appid
---

从 `list_bots` 确定 appid。全局菜单用 `get_qq_menu`，面板按 scope（c2c、group、channel、dm）调用 `list_qq_panels`，按 cursor 翻页。用 `get_qq_panel` 复核 panel_id。
1. 变更前用 `export_qq_menu_panels` 留存原配置，保护关联对象的 OpenID。只执行明确指定的变更。
2. `set_qq_menu` 覆盖整个菜单，menu 为 null 会清空。单面板用 `create_qq_panel`、`update_qq_panel` 或 `delete_qq_panel`。只改关联关系用 `update_qq_panel_targets`，op 为 add 或 del。
3. 批量提交用 `save_qq_panel_changes`，每次 changes、deleted_panel_ids 各最多 25 项。完整恢复才用 `import_qq_menu_panels`。提交后回读核对，结果不明时先查现状。
