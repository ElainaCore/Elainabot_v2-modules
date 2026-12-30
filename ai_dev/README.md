# AI开发与框架管理

开发执行模式可读写工作区、检查差异、运行测试并热重载插件；只读分析模式仅提供查询工具。

## 安装为模块

在「插件市场 → 模块」搜索「AI开发与框架管理」或 `ai_dev` 并安装。也可将本仓库的 `ai_dev/` 目录放入框架的 `modules/`。在「插件模块 → 模块」启用「AI开发与框架管理」后，从同名侧边栏入口打开页面。

未安装 `ai_llm` 时，页面只显示「外部连接」。可直接签发和管理密钥、查看调用日志，无需安装本地模型服务。启用 `ai_llm` 并刷新页面后会显示完整工作台，配置模型即可使用内置对话。

首次安装也可以在模块管理页上传 `ai_dev.zip`，文件名决定安装目录。**已有安装请先备份 `modules/ai_dev/data/`**。框架上传 ZIP 时会替换模块目录，升级后请在启用前恢复原有数据和配置。

从旧版升级时，先在后台停用「AI 开发助手」旧插件，再安装模块。模块兼容市场安装的 `plugins/AI开发插件` 和手动安装的 `plugins/ai_dev`。首次启用只从旧插件的数据目录导入 `runtime_config.json`，已有模块设置优先。旧会话和事件记录留在原目录，新对话从模块的 `data/` 开始。从 2.3.x 升级时，旧版内存中的临时授权会失效，请通过新版面板重新签发。

## 开发流程

单独询问「检查系统与框架状态」或「列出当前所有插件」时，工作台直接显示一次只读采样，不发送模型请求。带截图、选定目标或后续操作的任务仍由模型处理。机器人数量表示注册数量，连接情况需单独检查。

开启 Skills 后，工作台按当前任务提供运行状态、插件开发、故障诊断或代码审查指南。内置指南可直接使用，无需中央服务支持额外的注册接口。只有工具清单中存在 `load_skill` 时才能按枚举读取额外的中央 Skill。

启用「计划 → 开发 → 验证流程」后，复杂任务会被引导先读取必要证据，通过 `update_plan` 维护 pending / in_progress / completed 步骤，再修改、检查 Git diff、测试和报告结果。计划随当前会话事件保存，并在面板事件流显示。简单任务无需创建计划。此流程是模型工作指引，不代表测试必然通过；完成证据仍由现有执行校验器检查。

`batch_read` 支持并发执行 1–8 个独立只读查询，每项返回独立结果或错误；写入、测试、热重载和嵌套批量调用会被拒绝。需要完成证据的验证操作仍应直接调用对应工具。

## 设置

接口设为自动时，可以选择其他已启用接口的可用模型。仅在其他接口提供该模型时，会按优先级绑定所属接口。已移除的接口或停用的模型会回到可用的默认选择。温度支持 0 到 2 之间的小数，例如 `0.35`。

面板保存「自动」或清空附加要求后，刷新仍会保留该选择。运行配置中字符串字段的空值 `""` 表示明确清空，调用 `set_runtime` 时传入 `None` 可以撤销对应覆盖，重新继承旧设置。

内置对话从 2.6 起使用 AI LLM 1.6 或更高版本。升级时先更新 AI LLM。点击面板设置按钮可调整温度、历史用户轮数、单工具等待超时、相同参数失败上限、开发与分析附加要求，以及 Skills / MCP / Agent 中央能力。接口和密钥继续由中央 AI LLM 管理。

- 在「执行与上下文 → 推理强度」设置开发、只读分析及选定插件读取的推理强度。默认沿用中央 AI LLM 的接口和全局设置，选择「跟随模型」则使用模型自身的默认值。AI LLM 1.7 及以上版本会按模型能力调整档位，旧版跳过此设置。较高档位可能增加等待时间和用量。
- 开发、只读分析和选定插件读取均可持续调用工具。旧版 `max_iterations` 配置不再生效。历史轮数只影响新任务带入的对话。
- 执行中按 AI LLM 的「最大上下文 Token」、输入估算和模型返回的用量自动压缩。保留系统要求、当前用户输入和近期完整的工具调用，较早的记录提取为摘要。压缩只影响发送给模型的内容，原始会话和执行校验记录不受影响。
- 模型报告上下文超限时继续缩减历史并重试本次模型请求。压缩过程会显示在执行记录中。当前输入、附件和必要工具单独就超过模型容量时，任务会提示缩小输入或更换模型。
- 运行时可点击输入框旁的停止按钮。已完成的操作不会自动撤回。
- 单工具超时限制异步等待；已在底层线程或外部进程执行的操作可能继续运行，超时后应检查实际状态再决定是否重试。
- 同一工具和参数失败达到上限后拒绝再次执行，提示模型改变参数或方案。反复请求相同操作且结果不变、或连续无法通过执行校验时会停止并标记未完成。
- 源码读取、搜索和测试优先复用已成功的结果。压缩后可重新读取需要的源码。文件或配置变更后重新验证。
- 每个新用户请求单独跟踪执行进度，计划记录在会话事件中。

## 扩展内置工具

1. 在 `services/tool_handlers.py` 或独立业务模块实现异步函数，用关键字参数接收输入，返回字典。
2. 在 `services/tools.py` 的 `catalog` 添加一条 `Tool` 声明，填写名称、函数、说明和参数 Schema。默认仅开发模式可用。只读工具按需增加 `modes=("analyze", "reader", "review")` 中的角色。普通分析工具同时可用于 `batch_read`。
3. 按实际行为声明 `change="path"` 或 `change="config"`、成功标记 `success_key`、结果复用 `reusable` 和验证步骤 `verification`。文件写入工具使用 `path` 参数，以便执行器识别面板选定的只读目标。

`agent_tools.py` 统一处理超时、调用记录和重复执行。`agent_reader.py` 负责选定文件的只读任务，`agent_workflow.py` 负责模式判断与完成校验。保留 `agent.run_agent`、`tools.run_tool`、`tools.schemas_for_mode` 和 `tools.TOOLS_SCHEMA` 入口。外部连接的工具清单单独维护。

把框架根目录加入 `PYTHONPATH`，在模块仓库根目录运行 `python -m unittest discover -s ai_dev/tests`。

## 外部连接

点击「外部连接」。使用完整工作台时，入口位于顶部「自动接口」左侧。选择接入方式、权限和 **1–24 小时**有效期，或勾选「长期有效」。展开「授权范围」可调整本次需要的 Skill。

| 接入方式 | 适用客户端 | 如何连接 |
| --- | --- | --- |
| HTTP + WebSocket（默认） | 可发送 HTTP 请求的 AI 客户端 | 同一密钥先通过 HTTP 获取指南，再优先使用 WS。WS 无法建立时回退 HTTP |
| MCP · Streamable HTTP | 支持远程 MCP 和 Bearer 请求头的客户端 | 签发令牌，复制客户端配置，连接 `/mcp` |

默认选择「HTTP + WebSocket」和「允许读写」，新密钥默认勾选全部 Skill。只需查询时改选「仅读取」。短期密钥从签发起计时，默认 1 小时，即使未连接也会到期。MCP 令牌从首次初始化起计时。每把凭据在首次接入时独立绑定出口 IP，重复使用不续期。

「复制给 AI」会生成当前协议的接入说明。未指定任务时，AI 只报告接入结果，并根据本次授权的 Skill 和权限说明能做哪些事。说明中含密钥，仅发给可信客户端。

### 密钥管理

「外部连接 → 密钥管理」展示所有凭据的名称、编号尾号、协议、权限、范围数量、状态、绑定 IP 和有效期。密钥原文只显示一次，关闭或切换页面前请先复制。

- **修改**可更改名称、有效小时数、权限及 Skill 范围。调整后的时长仍从原计时起点计算，修改权限立即生效。更新客户端工具列表后再继续任务。
- **重新签发**可更换协议，并为该记录生成新密钥。旧令牌立即失效，新凭据重新绑定 IP，不影响其他记录。
- **吊销**使该凭据及其会话失效，保留管理记录。**删除**同时移除记录。**全部吊销**和切换远程 HTTP / WS 设置均影响所有有效密钥。已经执行的操作不会自动撤回。
- 2.4 起，密钥摘要和权限元数据保存在 `data/external_grants.json`，重启后按原到期时间继续生效。请保护该文件，不要分发到其他实例。工作台设置中停用 AI 开发能力会吊销全部密钥。试运行的源码只保存在内存中，重启后安装前需重新测试。

每条记录都有「调用日志」入口，可查看时间、操作、协议、来源 IP、状态码、调用结果及耗时，支持筛选失败和翻页。日志保存在 `data/external_calls.sqlite3`，每把密钥最多 500 条。未能识别凭据的请求无法归属到具体密钥。不会记录密钥原文、参数、源码和响应正文。吊销或重签保留历史，删除密钥时清除相关日志。

重启后，共用密钥和 MCP 令牌可以继续使用，IP 绑定和原到期时间保持不变。升级前签发的「旧版 HTTP」保留原规则，未兑换的仍可兑换一次，已兑换的继续使用原 `access_token`。如需可重复使用的密钥，在密钥管理中重新签发，旧凭据随即失效。「长期有效」的授权在主动吊销、重签或删除前没有固定到期时间。

### HTTP 首次连接与 WebSocket 回退

1. 首次使用 HTTP GET /skills，按需附加 ?skill_id=名称。通过请求头传 Authorization: Bearer <共用密钥>。目录和单个指南都包含 instructions、websocket 和 http_fallback。无需额外兑换令牌或重复读取指南。
2. 使用原请求的主机和端口，将路径替换成 websocket.path，协议按 websocket.schemes 从 http 切换为 ws、从 https 切换为 wss。握手复用原 Authorization 请求头，保持相同的出口 IP。不得将密钥写入 URL、消息体或转发给其他主机。代理需支持 WebSocket 升级。
3. 外部客户端优先通过 WS 调用工具。若客户端不支持 WS 或网络、代理导致握手失败，使用原密钥向 http_fallback.tools 发 GET，向 http_fallback.call 发 POST。只有 WS 支持实时订阅。HTTP 不会自动把第三方客户端切换为 WS。
4. 收到 401、403 或关闭码 4001 时停止并检查授权。遇到限流或工具报错时不要切换协议重试。无法确定写入结果时先查询当前状态，禁止自动重放。

原有可复用 HTTP 密钥和 2.9.0 的 WS 密钥均可使用两种协议，无需重新签发。旧版 WS 客户端仍可直连。MCP 令牌和旧版换票会话维持原协议。

成功连接会收到 `ready`，其中包含授权 Skill、方法、到期时间、续传编号 `stream` 和订阅说明。每条请求用一帧 JSON 文本，`id` 是客户端在当前连接中用于匹配应答的整数或短字符串。按需发送以下消息。

```json
{"id":1,"method":"tools/list"}
{"id":2,"method":"tools/call","params":{"name":"load_skill","arguments":{"skill_id":"plugin-development"}}}
{"id":3,"method":"watch_task"}
{"id":4,"method":"tools/call","params":{"name":"framework_status"}}
```

应答为 `type=response`，检查 `success`、`result` 和具体工具的运行结果。失败时查看 `status`、`error`。连接有 30 秒心跳，客户端需正常响应协议 Ping，也可发送 `{"id":5,"method":"ping"}`。HTTP、MCP、WS 共用同一套工具权限和执行锁。调用日志按密钥记录握手、工具调用与订阅，不保存消息正文。

| method | 所需 Skill | 参数和事件范围 |
| --- | --- | --- |
| `subscribe_logs` | `framework-health` | 框架日志时间、来源与级别 |
| `watch_errors` | `plugin-debug` | 错误时间、模块与来源等摘要 |
| `subscribe_events` | `bot-diagnostics` | `params.appid` 指定已授权且在运行的机器人，仅发送事件类型等元数据 |
| `watch_plugin` | `plugin-debug` | `params.name` 指定目录名，返回初始状态并推送加载、启停、处理器数量变化 |
| `watch_task` | 当前密钥 | 仅跟踪本连接工具的开始、完成和失败，不读取面板对话 |
| `unsubscribe` | 当前密钥 | `params.topic` 填要取消的订阅方法名，省略则全部取消 |

同一流内每类订阅仅保留一个目标。只有具备全局机器人权限时才提供全局日志、错误和插件订阅。事件帧带有 `type=event`、`seq`、`topic` 和 `data`，不含原始聊天、工具参数或异常堆栈。响应与事件可能交错到达。

已订阅的流断线后保留 120 秒、最近 200 条事件。客户端重新连接时携带原握手请求头，在原地址追加 `?stream=<流编号>&after=<最后收到的事件序号>`。未收到任何事件时用 0。按 seq 去重。收到 gap 提示时重新查询当前状态。流已过期、框架重启（关闭码 1001）或返回 409 时，先确认原连接已关闭，再新建连接并重新订阅。续传只补事件，不能自动重放操作。收到 401、403 或关闭码 4001 时停止并检查授权。每把密钥最多占用 4 条流，包含可续传的流。

<details>
<summary>外部客户端示例：先读 Skill，再优先通过 WS 列出工具</summary>

以下示例使用 Python 3.11+ 和 aiohttp。向 list_tools 传入客户端的 ClientSession、面板给出的完整 Skill 地址和密钥。仅在握手阶段遇到连接故障或返回允许回退的状态码时改用 HTTP。鉴权失败、证书错误和已发送请求的异常均交由调用方处理。

```python
import asyncio
import aiohttp
from yarl import URL

async def connect(client, skills_url, key):
    url = URL(skills_url)
    headers = {"Authorization": "Bearer " + key}
    async with client.get(url, headers=headers, allow_redirects=False) as response:
        if response.status != 200:
            raise RuntimeError(f"读取 Skill 失败，HTTP {response.status}")
        info = await response.json()
    ws = info["websocket"]
    target = url.with_path(ws["path"]).with_scheme(ws["schemes"][url.scheme])
    try:
        async with asyncio.timeout(8):
            socket = await client.ws_connect(target, headers=headers)
    except aiohttp.WSServerHandshakeError as error:
        if error.status not in info["http_fallback"]["handshake_statuses"]:
            raise
    except (aiohttp.ClientSSLError, aiohttp.ServerFingerprintMismatch):
        raise
    except (TimeoutError, aiohttp.ClientConnectionError):
        pass
    else:
        return info, socket
    return info, None

async def list_tools(client, skills_url, key):
    info, socket = await connect(client, skills_url, key)
    if socket is None:
        url = URL(skills_url).with_path(info["http_fallback"]["tools"])
        async with client.get(url, headers={"Authorization": "Bearer " + key},
                              allow_redirects=False) as response:
            if response.status != 200:
                raise RuntimeError(f"读取工具失败，HTTP {response.status}")
            return (await response.json())["tools"]
    try:
        ready = await socket.receive_json(timeout=8)
        if ready["type"] != "ready":
            raise RuntimeError("没有收到 ready")
        await socket.send_json({"id": 1, "method": "tools/list"})
        reply = await socket.receive_json(timeout=8)
        if reply["id"] != 1 or not reply["success"]:
            raise RuntimeError("读取工具失败")
        return reply["result"]["tools"]
    finally:
        await socket.close()
```

</details>

### 连接 MCP 客户端

面板生成的完整地址形如 `https://bot.example.com/api/ext/aidev/external/mcp`。客户端每次请求都需要携带 `Authorization: Bearer <MCP 令牌>`，令牌无需兑换。请勿将令牌放在 URL 中。

- **Codex** 默认「TOML · 含令牌」会将刚签发的 MCP 令牌填入 `http_headers`。复制到个人 `~/.codex/config.toml`，替换原有的 `[mcp_servers.elaina]` 块并重新连接。也可以选择「TOML · 环境变量」，单独复制令牌并设置进程环境变量 `ELAINA_MCP_TOKEN`。不要把令牌原文写进 `bearer_token_env_var`。[Codex MCP 配置](https://developers.openai.com/codex/mcp/)
- **Claude Code** 选择 JSON，将 `mcpServers.elaina` 合并到客户端配置。此格式包含明文令牌，请勿将其提交到仓库。[Claude Code MCP 配置](https://code.claude.com/docs/en/mcp)

可先让 AI「使用框架巡检 Skill，只读检查在线状态与最近的错误来源」。若客户端只支持工具，调用 `list_skills` 查看目录，再向 `load_skill` 传入 `{"skill_id":"framework-health"}`。支持 MCP 提示词的客户端也可从 `prompts/list` 选取同名指南，通过 `prompts/get` 获取内容。

服务端支持 `initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`、`resources/list`、`resources/read` 和上述提示词方法。采用 [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) 单次 JSON 响应模式，支持协议版本 `2025-11-25`、`2025-06-18`、`2025-03-26`。无需额外端口和 MCP 依赖。不建立独立 SSE 流，已授权的 GET 或 DELETE 请求返回 405。

外部 WS、HTTP 和 MCP 均不提供通用脚本、终端命令或工作区工具。工具执行前和结果返回前会核对授权，执行期间吊销密钥会阻止结果返回，无法撤回已发生的副作用。绑定特定机器人的接入不能修改全局配置、重载模块或执行其他全局写入。插件试运行和安装会运行宿主代码，请只向可信客户端授予这些权限。

### 修改框架与插件配置

勾选 `framework-settings` 后用 `get_framework_settings` 查看当前设置，用 `update_framework_settings` 批量修改。自动更新和依赖安装策略单独授权 `framework-automation`。管理密码、网络监听、信任代理和镜像源不开放。

勾选 `plugin-settings` 后用 `list_plugin_configs` 查询插件的配置文件，再用 `get_plugin_config` 读取过滤后的字段。`update_plugin_config` 接受 `name`、`file`、`revision` 和 `changes`。路径直接使用返回的 JSON Pointer，如 `{"/reply/enabled":true}`。当前支持插件 config 目录下的 YAML、JSON 和 data 下可识别的配置文件，单个文件不超过 256 KiB。只更新已有标量，包括列表内的字段。隐藏常见敏感字段和变量引用，请仅向可信客户端授权。

批量修改需要使用上次读取返回的 `revision`。传 `preview:true` 只校验和预览。正式保存时先备份到框架 `data/backup`，再原子替换和回读。版本冲突时重新读取并核对改动。框架设置保存后更新配置缓存，具体生效时间见 `restart_required`。插件配置不自动重载。如需重载，还应授权 `plugin-debug` 并明确要求执行。

### Skill 与权限

每个外部 Skill 都有一份操作指南、一条场景工作流、按本次授权提供的工具定义和配套资源。在「外部连接 → 授权范围」可查看每个场景的流程名称和资源数量。工作台的任务指南、中央 AI LLM 私有 Skill 和工作区工具继续独立管理。

| 场景 | Skill 名称 |
| --- | --- |
| 插件开发文档、源码检查、试运行和新插件安装 | `plugin-development` |
| 上传、测试、安装及已安装插件复测 | `plugin-delivery`、`plugin-testing` |
| 已注册插件接口、框架工具映射 | `plugin-routes`、`framework-interfaces` |
| 插件配置、框架自动更新与依赖策略 | `plugin-settings`、`framework-automation` |
| 框架巡检、设置、升级与重启 | `framework-health`、`framework-settings`、`framework-upgrade` |
| 机器人连接与配置、资料表 | `bot-diagnostics`、`bot-records` |
| 插件与指令排查、模块管理、扩展市场与卸载 | `plugin-debug`、`module-management`、`extension-market` |
| 聊天记录检索、发送与撤回 | `chat-search`、`qq-messaging` |
| 群管理、QQ 菜单与指令面板、运营统计 | `group-management`、`qq-menu`、`statistics-report` |

服务端仅开放所选场景包含的工具，始终保留 `framework_status`、`list_skills`、`load_skill`。默认「允许读写」，请只勾选本次需要的 Skill。仅读取时仍能查询所选范围内的聊天或资料。发消息、删除、重启等操作会在授权范围内直接执行。

#### 按需读取能力包

1. 调用 `list_skills` 查看授权目录、`workflow_title` 和 `resource_count`。已知名称时可直接加载。
2. 向 `load_skill` 传 `{"skill_id":"plugin-development"}`。原有的 `instructions` 和 `tools` 保持可用。`workflow.steps` 给出每一步的工具和适用条件，`tool_schemas` 提供参数、必填项和 `read_only` 标记，`resources` 只列文件索引。
3. 需要源码时再读取模板。以下 JSON 可用作 HTTP `POST /call` 的请求体，也可用作 WebSocket 或 MCP `tools/call` 的 `params`。

```json
{"name":"load_skill","arguments":{"skill_id":"plugin-development","resource":"templates/main.py.txt"}}
```

将结果中的 `content` 作为 `main.py` 改写。把 `resource` 换成 `templates/cases.json` 可取得三条配套用例，解析 JSON 文本后传入测试工具的 `cases`。HTTP 也可用 `GET /skills?skill_id=plugin-development&resource=templates/main.py.txt` 读取 `skill.content`。MCP 客户端可用 `resources/list` 发现资源，再将返回的 `uri` 原样传给 `resources/read`，从 `contents[0].text` 取正文。

工作流供客户端按目标选用，加载时不会执行步骤。只读授权会过滤写入步骤和写工具。资源中的示例参数需要按实际目标替换，举例提及的操作仍受当前授权限制。使用插件交付包的 `tools/zip_request.py` 时，在客户端本地执行 `python tools/zip_request.py 插件.zip` 即可生成静态检查请求。脚本只输出 JSON，提交前确认 ZIP 不含凭据和运行数据。

#### 维护能力包

以 [框架巡检](skills/framework-health/SKILL.md) 为例，在 `SKILL.md` 的 `metadata` 下声明工具、工作流和资源。原有仅声明 `title`、`tools` 的指南仍可加载。

| 声明 | 用途 |
| --- | --- |
| `tools` | 用空格列出已注册的工具名。工具参数从当前授权的实际工具生成，插件交付能力沿用原有独立授权 |
| `read_only_description` | 可选。当前场景只有查询工具时，使用这段说明展示可用能力 |
| `workflow` | 指向 `workflows/*.yaml`，由 `title` 和有序的 `steps` 组成。每步包含 `tool` 和 `action`，工具必须属于该 Skill |
| `resources` | 将相对路径映射到用途说明。参考资料、模板、示例分别放在 `resources/`、`templates/`、`examples/`，支持 Markdown、JSON 和纯文本。本地 Python 辅助脚本放在 `tools/` |

模块加载时校验并缓存声明的文件。单个工作流或资源限 64 KiB，使用 UTF-8。请求只在授权范围内匹配已登记的路径或 URI，服务端不会导入或执行资源脚本。修改文件后需重新加载模块。

### 让外部 AI 开发和测试插件

只需编写代码时，选择「仅读取」并勾选「插件开发与文档」。通过 `list_dev_docs` 查询 14 个文档主题，`read_dev_doc` 传 `{"doc_id":"ai"}` 读取本机的 `docs/AI.md`，用 `next_line` 作为下一页的 `start_line`。若框架未附带文档，`load_skill` 传 `{"skill_id":"plugin-development"}` 仍能取得模板索引和测试说明。静态检查 `check_plugin` 可以检查路径和语法，不会导入插件。

测试与安装需要「允许读写」密钥，勾选「插件开发与文档」或「插件上传与安装」。AI 在试运行请求中传 `target` 自选目录名，例如 `hello_demo`。名称以小写字母开头，最多 48 个小写字母、数字和下划线。禁止覆盖现有目录。同一把密钥可先后交付多个新插件，每次只保留最近一次试运行的源码。绑定特定机器人的 AI 开发助手不能安装全局插件。新密钥的插件权限与签发地址无关。已有密钥在管理页勾选所需 Skill 并保存后生效。

上传 ZIP 时用 `check_plugin_zip` 做静态检查，或用 `test_plugin_zip` 提交 `target`、`archive_base64` 和 `cases`。压缩前后均限制 512 KiB，可有一层外目录。试运行通过后用 `install_plugin` 提交 `revision`，再用 `test_installed_plugin` 复测安装快照。`test_existing_plugin` 对已启用的兼容插件复测当前磁盘源码，跳过配置和运行数据。

用 `search_interfaces` 查找框架内部路径对应的工具。用 `list_plugin_routes` 查询插件注册表。读写授权可用 `call_plugin_route` 传 `plugin`、`method`、`path`、`query` 和可选的 JSON 对象 `body`。仅支持公开路由和插件明确开放给外部 AI 的路由。受保护的处理函数设置 `__ai_access__ = True` 会允许已获授权的外部 AI 实际执行它，须自行核验业务权限。请求不携带面板身份，仅模拟常用查询和 JSON 字段，响应只返回最多 64 KiB 的 JSON 或纯文本。

**此权限允许以框架进程的系统权限执行 Python，请仅交给完全信任的客户端。** 指定目录只限制安装器的目标。测试使用临时进程、空白配置和模拟发送器，不能隔离插件主动发起的网络访问、文件读写或其他副作用。安装会把插件加载到正在运行的框架，撤销凭据不会卸载已安装的插件。

下面这段任务可直接交给已接入的客户端。

> 使用 plugin-development Skill，先查本机开发文档，编写一个响应「问好 小明」的插件。检查语法，测试群聊成功、私聊缺参和无关消息不触发。全部通过后安装并复测，报告插件目录、处理器和实际捕获的回复。

MCP 使用 `tools/call`，HTTP 使用 `POST /call`，两者共用相同的工具名和 arguments。先将下列示例中的 files 交给 `check_plugin`。之后提交完整试运行请求。

```json
{
  "name": "test_plugin",
  "arguments": {
    "target": "hello_demo",
    "files": [
      {"path": "main.py", "content": "from core.plugin.decorators import handler\nfrom core.message.event import MESSAGE_TYPES\n\n@handler(r'^问好(?:\\s+(.+))?$', name='问好', event_types=MESSAGE_TYPES)\nasync def greet(event, match):\n    name = match.group(1)\n    await event.reply(f'你好，{name}！' if name else '请提供名字', msg_type=0)\n"}
    ],
    "cases": [
      {"scene": "group", "text": "问好 小明", "reply_contains": "你好，小明！"},
      {"scene": "private", "text": "问好", "reply_contains": "请提供名字"},
      {"text": "无关消息", "expect_match": false}
    ]
  }
}
```

- `files` 需要包含唯一入口 `main.py`。路径相对于插件目录，可传多文件，最多 48 个 UTF-8 文本文件、合计 512 KiB。支持 `.py`、`.md`、`.html`、`.css`、`.js`、`.json`，不接受依赖清单、绝对路径、运行数据或任意命令。需要的第三方依赖由管理员提前安装。
- `cases` 最多 8 条，默认模拟普通用户私聊，可用 `as_owner: true` 模拟主人。省略用例时只检查编译、导入、加载与卸载。试运行进程限时 20 秒，结果中查看 `passed`、`handlers`、`cases` 和 `errors`。调用成功仍需检查 `passed`。每个用例中的 `matched` 表示实际执行了指令处理器，`handled` 表示框架已处理事件。权限拦截时可能出现 `handled=true` 和 `matched=false`。
- 测试通过后，提交 `{"name":"install_plugin","arguments":{"revision":"上一步返回的 revision"}}`。服务端只使用本次授权中通过测试的源文件快照，不复制测试产生的配置。已有、已停用或保留目录会被拒绝。加载失败时撤回本次新增目录，插件代码已经产生的外部副作用无法自动撤回。
- 安装后调用 `test_installed_plugin`，只传 `{"cases":[{"text":"问好","reply_contains":"请提供名字"}]}`。返回安装时快照的测试结果和当前框架的 `live_status`，不向真实 QQ 发送测试消息。修改权限或范围、再次试运行、重启、凭据过期、吊销或重新签发后，旧快照失效。

### 地址与代理

接入 API 挂载在 `/api/ext/aidev/external` 下。从公网 IP、域名或端口映射地址打开后台时，接入地址沿用当前浏览器的协议、主机和端口。从本机打开时，可为同机客户端选择回环地址，远程接入可使用服务器监听的网络地址。若服务器位于 NAT 后，请用映射后的公网地址打开后台。

远程默认使用 HTTPS。直连时，模块使用实际连接对端的 IP。有反向代理时，请将框架端口仅绑定回环，由同机代理提供公网入口，再开启框架配置 `web.trust_forwarded_headers`。单层代理可覆盖 `X-Forwarded-For` 为实际客户端 IP，并覆盖 `X-Forwarded-Proto` 为当前外部协议。该方式要求 `X-Forwarded-For` 只有一个地址。代理链、重复地址头和原始 CDN 访客头均无法作为绑定依据。[MDN 转发 IP 验证说明](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/X-Forwarded-For#selecting_an_ip_address)

### CDN 或多层代理

1. 由源站认证 CDN 回源，再从已认证的连接恢复访客 IP。Cloudflare 可使用专属于该站点的回源 mTLS，或使用 Tunnel 并关闭源站的公网直连入口。使用 Cloudflare 时，请保留访客的原始 IPv6，避免用 Pseudo IPv4 覆盖原始地址。[Cloudflare 回源信任要求](https://developers.cloudflare.com/fundamentals/reference/http-headers/#trust-visitor-ip-headers)
2. 为框架进程设置环境变量 `ELAINA_AI_DEV_PROXY_SECRET`，使用一份独立的随机值，例如 `python -c "import secrets; print(secrets.token_urlsafe(32))"`。令牌仅存放在服务端。
3. 由最靠近框架的同机代理覆盖 `X-Elaina-Proxy-Token` 为相同的令牌，覆盖 `X-Elaina-Client-IP` 为已验证的真实访客 IP。代理同时覆盖 `X-Forwarded-For` 为该 IP，覆盖 `X-Forwarded-Proto` 为实际外部协议。Nginx 可在可信回源链路上用 Real IP 模块恢复 `$remote_addr`，再把它填入两个 IP 头。[Nginx Real IP 配置](https://nginx.org/en/docs/http/ngx_http_realip_module.html)

框架启用代理令牌后，所有代理接入都必须通过同机验证。单一地址、代理令牌或可信来源缺失时，兑换和会话调用会返回 HTTP 403。代理日志应省略 `X-Elaina-Proxy-Token`，该令牌也应留在代理与框架之间。

在接入窗口开启「允许远程明文 HTTP / WS 接入」后，也可以使用可达的 HTTP 或 WS 地址。明文连接会暴露凭据和数据，公网请用 HTTPS 或 WSS。代理日志应省略 `Authorization` 请求头和凭据响应正文。[OWASP REST API 安全指南](https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html#https)

### 接口参考

签发请求可使用 `{"label":"工作电脑","hours":2,"protocol":"mcp","read_only":true,"skill_ids":["framework-health","plugin-debug"]}`。省略接入方式和权限时默认为 HTTP + WS 共用短期密钥和允许读写。protocol 取 http 或 mcp，旧参数 ws 按 http 处理。省略时长默认为 1 小时，显式传 `hours: 0` 表示长期有效。新建时省略 `skill_ids` 会选中全部场景，修改时省略则保留原范围，空数组和未知名称会被拒绝。

只授权插件开发、试运行与安装时，可提交 `{"hours":1,"protocol":"http","read_only":false,"skill_ids":["plugin-development"]}`。切勿将插件目录作为签发参数。`secure_delivery` 表示此密钥是否有试运行与安装权限。

| 方法和路径 | 用途 | 凭据 |
| --- | --- | --- |
| `GET /access` | 查询授权状态、绑定 IP、到期时间及 HTTP 设置 | 框架面板登录 |
| `POST /settings` | 切换 HTTP 接入，提交 `{"allow_http": true}` 或 `{"allow_http": false}` | 框架面板登录 |
| `POST /access` | 按 `protocol`（`mcp` 或 `http`）签发凭据，仅本次响应返回 `key` | 框架面板登录 |
| `GET /access/logs` | 查询指定 grant_id 的调用记录，按需传 before（上一页末尾 id）或 failures=1 | 框架面板登录 |
| `POST /access/update` | 提交 `grant_id` 和待修改的 label、read_only、hours 或 skill_ids | 框架面板登录 |
| `POST /access/rotate` | 提交 `grant_id` 及可选新设置，重签并返回新 key | 框架面板登录 |
| `POST /access/revoke` | 按 `grant_id` 吊销单把密钥，保留记录 | 框架面板登录 |
| `POST /access/delete` | 按 `grant_id` 停止授权并删除记录 | 框架面板登录 |
| `DELETE /access?all=1` | 吊销全部有效凭据 | 框架面板登录 |
| `POST /mcp` | 处理 MCP JSON-RPC 请求及通知 | `Authorization: Bearer <MCP 令牌>` |
| `POST /session` | 兼容旧客户端，可选。签发会话令牌，无需请求体 | `Authorization: Bearer <HTTP 密钥>` |
| `GET /ws` | WebSocket 握手、工具调用和实时订阅 | `Authorization: Bearer <共用密钥>` |
| `GET /skills` | 获取已授权的 Skill 目录，用 `skill_id` 读取能力包，另传 `resource` 读取单个资源 | `Authorization: Bearer <HTTP 密钥或会话令牌>` |
| `GET /tools` | 获取 OpenAI function 工具描述与参数定义 | `Authorization: Bearer <HTTP 密钥或会话令牌>` |
| `GET /interfaces` | 列出当前框架后台路由、对应的外部工具及各路由的适用范围 | `Authorization: Bearer <HTTP 密钥或会话令牌>` |
| `POST /call` | 执行 `{"name":"工具名","arguments":{...}}` | `Authorization: Bearer <HTTP 密钥或会话令牌>` |

2.5 起新签发的 HTTP 密钥支持直接访问，管理接口返回 `reusable_http: true`。同一密钥可在有效期内多次使用。`GET /skills` 返回操作说明 `instructions`、授权目录或指定指南，以及到期时间 `expires_at`（Unix 秒，长期有效时为 `null`）。来源 IP 不符返回 403。遇到 401 停止请求，检查授权、令牌类型和有效期。

兼容接口 `POST /session` 仍返回 `access_token`、`version`、`skill_ids`、`skills_path` 和 `call_path`。单选时附带 `skill.instructions`。对可复用密钥重新申请会话会替换上一枚会话令牌，密钥仍可用，到期时间不变。

以下示例演示首次请求和 WS 无法连接时的 HTTP 调用。客户端已经从凭据库取出密钥。

```sh
BASE=https://bot.example.com:8443/api/ext/aidev/external
curl --fail-with-body "$BASE/skills?skill_id=framework-health" \
  -H "Authorization: Bearer $ELAINA_HTTP_KEY"
curl --fail-with-body "$BASE/tools" \
  -H "Authorization: Bearer $ELAINA_HTTP_KEY"
curl --fail-with-body -X POST "$BASE/call" \
  -H "Authorization: Bearer $ELAINA_HTTP_KEY" \
  -H 'Content-Type: application/json' \
  -d '{"name":"framework_status","arguments":{}}'
```

### 可调用的框架能力

| 范围 | 操作 |
| --- | --- |
| 框架与维护 | 运行指标、依赖、日志元数据、版本、更新日志、官方更新、进度与重启 |
| 机器人 | 连接状态、启停、消息及行为配置、插件机器人绑定 |
| 消息与群 | 文本、Markdown、图片及附件发送与回复、指定消息撤回、会话列表、历史分页、单条查询和正文搜索、群资料刷新、群备注、成员角色、禁言 |
| 统计与数据 | 今日汇总、历史日期、排行、群生命周期事件、趋势图、指定机器人资料表的分页查询、搜索和按主键删除 |
| 插件与模块 | 已安装扩展、配置文件名、文件级启停、重载、指令、卸载、市场目录与详情 |
| QQ 菜单与面板 | 全局菜单、指令面板、关联对象、批量变更、配置导出与导入 |

`/interfaces` 以框架实际注册的后台路由生成清单，`tools` 字段列出对应的可调用工具名。工具可能为多个后台路由提供统一入口，例如 `get_statistics` 的 `view` 参数。`/tools` 返回精确的请求参数。

从旧版升级后，机器人相关工具继续读取 `data/plugin_bots.yaml` 中原有的 `ai_dev` 绑定。框架更新使用官方提交校验和备份，卸载扩展保留 `data/` 与 `config/`。面板登录、账号扫码、原始凭据、可执行源码编辑和上传、通用代理、任意文件路径与原生 SQL 由其管理端权限控制。外部会话失效时返回 `401`。外部操作串行执行，已有操作时返回 `409`；有副作用的请求超时后先查询当前状态。

### QQ 消息操作

以下请求都提交到 `POST /call`。`appid` 取自 `list_bots`，聊天 OpenID 可从 `list_chats` 获取。发送时 `target_type` 为 `group` 或 `private`，查询和撤回时 `chat_type` 为 `group` 或 `user`。

| 工具 | 用途 |
| --- | --- |
| `send_qq_message` | 发送文本或 Markdown，成功时返回 QQ 的 `message_id`，有平台引用 ID 时也返回 `reference_id` |
| `send_qq_image`、`send_qq_attachment` | 发送 base64 图片、视频、语音或文件，编码前大小约限 512 KiB |
| `list_chats`、`get_chat_history` | 列出会话和分页查历史，下一页传 `next_cursor`，首次查询可从 `last_msg_id` 获取今日最近的可回复消息 ID |
| `get_qq_message`、`search_chat_messages` | 按消息 ID 查一条记录，或按日期和正文关键词搜索本地历史 |
| `recall_qq_message` | 按机器人、会话和 QQ 消息 ID 撤回，`history_updated` 表示框架本地记录已标记，查询时可见 `recalled: true` |

发送时可传 `message_id` 回复已有消息，或传 `event_id` 使用事件回复。通过 `quote_message_id` 可以引用同一会话中的已记录消息，也可以直接传历史返回的 `REFIDX_` 引用 ID。

```json
{"name":"send_qq_message","arguments":{"appid":"12345","target_type":"group","target_id":"GROUP_OPENID","text":"测试消息"}}
```

```json
{"name":"get_chat_history","arguments":{"appid":"12345","chat_type":"group","chat_id":"GROUP_OPENID","limit":20}}
```

```json
{"name":"recall_qq_message","arguments":{"appid":"12345","chat_type":"group","chat_id":"GROUP_OPENID","message_id":"发送返回或历史记录中的 QQ 消息 ID"}}
```

## 流程稳定性

- Python 文件新建和编辑都会先做 AST 语法检查；不合法内容不会落盘，返回行号与错误原因供模型修正。
- 文件写入采用同目录临时文件加原子替换，并串行处理本进程的写入，减少中断造成文件不完整的风险。
- `verify_change` 在语法、测试或重载失败时停止后续阶段，返回已执行步骤、差异和修复提示。
- 完成校验识别批量查询以及组合验证中的成功步骤，减少因遗漏证据导致的重复调用；仍要求必要的真实修改与验证。

## 查看文件改动

对话中会显示「文件改动」区域，列出本轮成功新增、修改、删除的文件。展开每次操作可查看红绿代码差异、旧行号与新行号，以及增加/删除行数。运行时与历史对话共用同一份工具结果记录，也可在工具调用详情查看。

差异对应每次工具操作前后的文本，不依赖 Git，也不混入之前已有的工作区改动。同一文件多次编辑会分别显示操作记录。大文件或敏感文件只显示说明；过长差异会截断并标注。升级之前的历史记录未保存差异，无法补出当时的修改内容。
