---
name: framework-upgrade
description: 检查官方版本、更新环境和升级进度，按明确要求执行升级或重启。
metadata:
  title: 框架升级与重启
  read_only_description: 检查版本、部署条件、更新日志和已有升级任务的进度。
  tools: framework_version framework_update_environment check_framework_update framework_changelog list_update_mirrors start_framework_update framework_update_progress restart_framework
  workflow: workflows/update.yaml
  resources:
    templates/upgrade.md: 升级前后核验记录
---

先读 `framework_version`、`framework_update_environment` 和 `check_framework_update`，确认已安装版本、候选提交、部署方式及目录是否可写。用 `framework_changelog` 摘要变动，需要诊断下载时查 `list_update_mirrors`。
先查 `framework_update_progress`，is_updating 为真时只跟进已有任务。用户明确要求更新后才调用 `start_framework_update`，优先锁定已核对的提交。未授权重启时显式传 auto_restart=false。
间隔查询进度，区分已启动、已完成、失败与连接中断。只有用户明确要求重启才调用 `restart_framework`。重启后先用仍有效的原凭据重新连接并复查版本。授权已失效时停止并报告，不能把断线当作升级成功。
