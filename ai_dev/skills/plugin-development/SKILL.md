---
name: plugin-development
description: 查阅 ElainaBot v2 开发文档，编写多文件插件，检查语法，模拟指令并交付通过测试的新插件。
metadata:
  title: 插件开发与文档
  tools: list_dev_docs read_dev_doc check_plugin check_plugin_zip get_plugin_details
---

## 查文档与编写

简单文本指令可直接改写下方示例。用户要求仅依据 Skill 时直接使用本指南，无需查看项目目录。需要框架细节时用 `read_dev_doc` 传 `{"doc_id":"ai"}`，按需续读。需要选专题时用 `list_dev_docs` 查看 structure、events、messages、interactions、groups 或 extensions。

下面是一份可直接验证的 `main.py`。实际交付时使用用户指定的功能和名称。

```python
from core.message.event import MESSAGE_TYPES
from core.plugin.decorators import handler

__plugin_meta__ = {"name": "问好", "version": "1.0.0"}

@handler(r"^问好(?:\s+(.+))?$", name="问好", event_types=MESSAGE_TYPES)
async def greet(event, match):
    name = match.group(1)
    await event.reply(f"你好，{name}！" if name else "请提供名字", msg_type=0)
```

唯一入口为 main.py。其他文件用相对导入，显式导入注册处理器的模块。需要配置时在文件顶部导入 `from core.plugin.context import ctx` 并用 `ctx.ensure_config` 创建。敏感指令和回调分别核验权限。资源用插件相对路径，后台任务在卸载时清理。

## 检查、测试与交付

1. 用 `check_plugin` 提交 `files` 数组。每项是 `{"path":"main.py","content":"完整源码"}`，去掉插件目录前缀。路径使用英文、数字、下划线、短横线、点和正斜杠。支持 py、md、json、html、css、js，最多 48 个 UTF-8 文件、合计 512 KiB。不要提交密钥、运行数据、依赖安装脚本或 data、config 目录。
2. 检查本次授权的工具名。没有 `test_plugin` 时交付源码和静态检查结果，说明未运行和安装。试运行需开启「允许读写」并选择本 Skill。已有 ZIP 可使用 check_plugin_zip 和 test_plugin_zip，把 files 换成 archive_base64，内容是原始 ZIP 字节的标准 Base64。
3. 用 `test_plugin` 自行指定新目录 `target`（例如 `hello_demo`），同时传完整 `files` 和 `cases`。目录名用小写字母开头，最多 48 位小写字母、数字或下划线，不传路径。重名时选择新的未占用名称，不覆盖已有插件。用例可写为 `[{"text":"问好 小明","scene":"group","reply_contains":"你好，小明！"},{"text":"问好","reply_contains":"请提供名字"},{"text":"其他","expect_match":false}]`。默认私聊、普通用户、预期命中。需要时用 as_owner 模拟主人。一次最多 8 例，省略 cases 仅验证加载与卸载。模拟发送器会捕获回复，外部网络、文件和后台任务可能真实运行。只对已授权的可信代码试运行。
4. 检查 passed、handlers、routes、cases 和 errors。需要实测路由时，安装后按 plugin-routes 指南重新查询线上注册表。失败时修正源码，重新提交完整文件。遇到缺依赖，列出缺失项交给管理员处理。测试进程不连接真实 QQ 账号，无法验证真实平台权限、线上配置和其他插件的交互。
5. 只有用户要求安装且测试通过时，向 `install_plugin` 传 `{"revision":"上一步返回的版本摘要"}`。安装使用当前密钥最近一次通过测试的目录和源码，立即加载新插件。核对试运行响应的 target 后再安装。超时后先查 `plugin_delivery_status`，核对 installed_by_grant、loaded、enabled 和 handler_count，再报告安装路径、实测结果及未验证部分。
6. 安装后可调用 `test_installed_plugin`，只传 cases 数组。它在新进程中复测本次安装时的源码快照，live_status 是当前框架的加载状态。区分模拟回复和真实 QQ 收发，线上后续修改不会包含在快照中。
