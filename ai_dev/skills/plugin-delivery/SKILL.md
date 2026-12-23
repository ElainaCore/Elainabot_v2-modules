---
name: plugin-delivery
description: 通过 WebSocket、HTTP 或 MCP 将外部源码、ZIP 传给 ElainaBot，模拟测试，按测试版本安装并验证加载状态。
metadata:
  title: 插件上传与安装
  read_only_description: 静态检查插件源码或 ZIP 的路径和语法。本次不能试运行或安装。
  tools: check_plugin check_plugin_zip
  workflow: workflows/zip.yaml
  resources:
    tools/zip_request.py: 在本地将 ZIP 编码为 check_plugin_zip 请求，不联网
    resources/recovery.md: 超时、断线和重启后的交付判断
    templates/cases.json: 插件测试指令的正反例，按上传插件改写
---

## 上传与测试

需要生成 ZIP 请求时，可在本地运行 `python tools/zip_request.py 插件.zip`，将输出的 JSON 用作 HTTP 请求体或 WS、MCP 的 params。脚本只编码文件，提交前自行核对包内内容。需要模拟指令时按本次插件改写 `templates/cases.json`。断线后按 `resources/recovery.md` 核对交付状态。

1. 先看本次工具列表。WebSocket 收到 ready 后用 tools/list，上传、测试、安装均用 tools/call，params 传 name 和 arguments。按 id 匹配响应，断线后先查安装状态，不自动重放请求。HTTP 用 POST /call，MCP 用 tools/call。只查语法时调用 check_plugin 或 check_plugin_zip。没有 test_plugin 时只交付检查结果。
2. 传源码时，test_plugin 的 files 是包含 path、content 的对象数组。传 ZIP 时，用 test_plugin_zip 把 files 替换为 archive_base64。直接对 ZIP 字节做标准 Base64 编码，去掉换行，不传本地路径、URL 或 data 前缀。两种格式选一种即可，无需重复上传。
3. main.py 放在根目录，ZIP 可带单层外目录。支持 py、md、json、html、css、js 文本，UTF-8 编码，最多 48 个文件，压缩前后各不超过 512 KiB。使用英文文件名。不传密钥、data、config、缓存、链接或依赖包。目录名 target 由你选，用小写字母开头，最多 48 位小写字母、数字和下划线，不能覆盖已有目录。

## 安装与验收

调用 test_plugin_zip 时复用已检查过的 archive_base64，在 arguments 中补充 target 和 cases。只做静态检查时无需准备目录和用例。

只试运行用户已授权的可信代码。模拟进程仍可读写文件和访问网络。检查 passed、cases、errors、handlers、routes。省略 cases 仅测加载和卸载，失败时修复后重传完整文件。

用户明确要求安装且通过测试后，用同一密钥调用 install_plugin，只传返回的 revision。只支持最近一次通过测试的版本。核对 target、loaded、enabled，再用 test_installed_plugin 传 cases 复测安装快照。超时先用 plugin_delivery_status 查结果。重启后内存中的待安装版本会清空，已落盘的插件继续保留，先确认现状再操作。
