---
name: plugin-testing
description: 检查已安装插件的指令、加载状态，用服务器当前磁盘源码和模拟消息做回归测试。
metadata:
  title: 已安装插件测试
  tools: list_plugins get_plugin_details list_handlers test_existing_plugin
---

## 确定目标

已知插件目录名时直接用 get_plugin_details，未知时用 list_plugins。需要确认指令时查 list_handlers。只读授权下报告加载状态与可用证据，不执行插件代码。

## 模拟指令

已获得用户测试授权且插件可信时，用 test_existing_plugin。按插件规则替换示例，至少 1 条，最多 8 条。

```json
{"name":"ping_demo","cases":[{"text":"插件测试","scene":"group","reply_contains":"运行正常"},{"text":"插件测试","scene":"private","as_owner":true},{"text":"其他","expect_match":false}]}
```

支持按插件交付规范安装、已启用且以 main.py 为入口的小型插件。读取当前磁盘快照，跳过 data、config 和缓存。测试会运行 Python，网络和文件操作可能真实发生。不要把密钥、用户记录或生产配置复制到测试中。

逐条检查 passed、matched、replies 和 errors。handled 为真可能仅表示权限拦截。报告 revision、匹配结果、实际回复和覆盖范围。模拟发送器不验证真实 QQ 发送、线上配置或其他插件交互。缺依赖、文件结构不兼容或超时时，记录限制并停止重复尝试。
