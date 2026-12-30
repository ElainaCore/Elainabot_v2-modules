# AI LLM

ElainaBot 的统一模型服务。集中管理接口、密钥、模型目录、优先级、请求执行和工具调用。业务插件管理自己的配置、消息路由、人格、会话、记忆和调度。

开发者可先阅读[架构与扩展指南](architecture.md)，了解新增协议、任务、原生能力和插件工具的接入方式。

## 能力

- 2.0.0 新增每接口限流和多密钥调度、原生 Token 计数、缓存统计、费用预算及并行只读工具。下文有各项设置的生效范围。
- 向量、重排、知识库、ASR、TTS、联网搜索、文件理解和后台批处理参见[原生接口、知识库与批处理](native.md)。
- OpenAI Chat Completions、Responses、兼容中转、Gemini 原生等协议适配。
- 模型获取与测活、能力自动检测、按任务路由、故障切换、原生流式工具调用。
- 文本和多模态消息输入、结构化输出、生图接口、审核接口。
- 调用级工具与插件私有工具注册；完整保留 JSON Schema，支持同步函数、异步函数、实例绑定方法。
- 工具执行轮数、超时、必要工具校验、按运行或会话 ID 中断。
- 可选的中央 Skills 和公网 HTTPS MCP 工具发现与调用。
- 调用日志、Token 用量、延迟和故障切换记录。
- 可选的无状态上下文预算控制；只处理本次传入的消息，不保存历史。

视觉输入沿用 OpenAI `content: [{type: "text", text: "..."}, {type: "image_url", image_url: {url: "..."}}]` 格式。Chat Completions 保留该结构，Responses 转换为 `input_image` 并保留 `detail`；Gemini 原生将 `data:image/...;base64,...` 转为 `inlineData`，远程图片请调用方先下载为 data URL。Gemini 不会静默丢弃不支持的远程图片输入。模型本身需支持视觉。

## 启用

1. 安装并启用 `ai_llm` 模块。
2. 在模块面板配置接口、API Key、模型与优先级。
3. 业务插件从公开配置中选择 `provider_id` 和 `model`，不重复保存接口密钥。

```python
from modules.ai_llm import get_service

service = get_service()
if service is None or not service.available():
    raise RuntimeError('请安装、启用并配置 AI LLM 模块')

result = await service.complete(
    messages=[{'role': 'user', 'content': '你好'}],
    system_prompt='请简洁回答。',
    consumer_plugin='my_plugin',
    session_id='my_plugin:user-1',
    prepare_context=False,  # 业务插件已管理历史时关闭中央裁剪
)
text = result['text']
```

### 迁移和保存配置

中央模块没有配置接口时，依次检查 `plugins/ai_dev`、`plugins/AI开发插件`、`modules/ai_dev`、根目录下的 `ai_dev`。读取首个含接口字段或有效预设的 `data` 目录，同目录的 `runtime_config.json` 和 `ai_presets.json` 一起迁移。仅含温度等偏好的目录会跳过。

面板加载成功后才可保存。单张接口卡片、任务路由、预算和扩展能力分别保存。HTTP 客户端应先 GET `/config?section=...`，PUT 时带回该分区的 `revisions`，更新单个接口用 `provider`，删除用 `delete_provider_id`。服务重启或其他页面已修改同一设置时会返回 HTTP 409，请保留草稿，刷新并核对最新配置后再保存。地址留空会报错，密钥留空沿用原值，删除主密钥需勾选移除选项。修改 MCP 请求头时，未改动的掩码项会按原名保留。

### 模型能力与智能路由

中央服务根据实际调用记录各接口下每个模型的流式输出、工具调用、流式工具、图片理解、结构化输出和推理能力。普通调用不会附带探测请求。推理能力以服务商返回的推理事件或用量为依据。未验证的能力保留为未知，超时和限流不会把它改为不支持。更换地址、密钥、接口类型或对话路径后会清除该接口的旧结论。

在「模型服务」展开接口，可主动检测单个模型或勾选的模型。检测使用固定问题、临时测试函数和一张本地生成的纯色图片，不带聊天记录，也不执行任何工具。每个模型通常需要 5 至 6 次请求，会消耗额度。批量检测每批最多 20 个模型，可以停止后续批次。检测不会改变勾选状态和排序。检测结果反映测试请求的表现，复杂 Schema 或工具组合仍需接口实际支持。

智能路由默认开启。可在「模型服务」为下列任务分别指定首选接口和模型。调用方通过 `service.supports_model_routing` 判断版本，在 `complete()` 或 `stream_complete()` 中传入 `task_type`。

| 取值 | 陪伴插件中的用途 |
|---|---|
| `chat` | 日常对话，省略时默认使用 |
| `vision` | 图片理解，消息中有图片时自动识别 |
| `review` | 使用聊天模型完成的内容审核 |
| `auxiliary` | 摘要、反思等辅助工作 |

调用方手选的接口限制候选范围，指定模型后仅用该模型。开启自动故障切换时，服务结合请求需要的能力、近期故障、任务首选与原有优先级排序。关闭自动故障切换时仍使用任务首选，但只请求一个候选。关闭智能路由可继续按原接口与模型优先级选择。多轮工具任务在执行工具或开始发送正文后不再换模型重放。

仅指定模型时，即使关闭自动切换，也会在所有启用接口中查找该模型并使用一个匹配项。手动停用的模型不会因测活成功而重新启用。一键测活默认跳过停用项。

「流式接口测试」的 Token 预览与实际请求共用模型选择、全局及临时提示词和输出上限。默认输出上限为 200。预览显示预计使用的接口和模型，测试时发生切换会按实际模型重新计算。

### 接口流量与多密钥

「模型服务」中每个接口默认并发 4、每分钟请求数不限制、排队最长 30 秒。设为 0 秒会在没有可用名额时立即返回排队超时。每次实际请求各占一次频率，包括工具续问、主动检测和兼容重试。模型等待上限也约束中央排队时间。多个接口独立排队，智能路由会优先考虑当前有空位的可用接口。

主密钥与已启用的附加密钥按顺序轮换。每把密钥可单独设置每日 Token 上限。密钥池遇到 HTTP 401、403、余额不足或限流时会冷却对应密钥，在上游明确拒绝请求且尚未输出时尝试下一把。优先采用服务商给出的 Retry-After，默认冷却 60 秒。单密钥遇到未说明等待时间的 429 时先冷却当前模型。批处理在首次上传后绑定相同密钥，任务未完成前请保留原密钥。

插件可用 `service.classify_error(error)` 判断超时、排队超时、网络故障、认证、余额、限频、预算、参数不支持和上下文超限等类别。接口拒绝推理强度、缓存、并行等可选参数时，模块仅针对明确拒绝的字段重试。工具已执行或正文已投递时不会切换候选重复执行。

### Token 与上下文

在「模型服务」为模型填写窗口和分词方式。窗口优先取管理员配置，再读模型列表中的窗口字段，最后匹配已知的公开模型 ID。未识别时显示未知。部分预设参考 [GPT-4o](https://developers.openai.com/api/docs/models/gpt-4o)、[GPT-4.1](https://developers.openai.com/api/docs/models/gpt-4.1)、[GPT-5](https://developers.openai.com/api/docs/models/gpt-5) 和 [o3](https://developers.openai.com/api/docs/models/o3) 的公开规格。中转商限制不同时请手动覆盖。

- 自动或本地分词在需要时使用 `tiktoken`。首次载入编码表可能需要网络。接口包装、图片及工具协议开销无法仅从文本精确还原，面板将这些结果标为估算。未知编码或载入失败时使用本地估算。
- 选「远程接口」会向同一服务商发送待计数的输入。已配置窗口或预算时，每轮生成前也会预检。原生计数路径采用 [Responses input_tokens](https://developers.openai.com/api/reference/resources/responses/subresources/input_tokens/methods/count) 或 [Gemini countTokens](https://ai.google.dev/api/tokens)。Chat 转为 Responses 计数仍标为估算。不支持计数端点时可改用本地模式。
- 预检优先保留系统指令、最近一次提问和本轮工具结果。允许压缩时按完整轮次减少旧消息，并按剩余空间限制输出。当前输入本身超限时返回明确错误。调用方可在发送前读取 `remaining`、`output_limit`、`source` 和 `exact`。

```python
info = await service.count_tokens(messages, provider_id='provider', model='model',
                                  tools=tools, max_tokens=2048, consumer_plugin='my_plugin')
```

### 提示缓存、用量与预算

提示缓存默认交给服务商。兼容接口可选择稳定的 `prompt_cache_key` 或请求 `prompt_cache_retention=24h`，缓存键按接口、模型和插件生成。关闭时不传缓存提示。服务商能否命中、是否自动缓存及留存时间由服务商决定。模块不在本机按提示词重放旧答案。[OpenAI 缓存说明](https://developers.openai.com/api/docs/guides/prompt-caching)

1. 在模型的价格设置中录入每百万 Token 的输入、输出和缓存命中单价。所有接口须使用同一币种。缓存价空缺时沿用输入价，未定价请求单列。
2. 在「用量与预算」按日期、插件、任务、模型、接口或操作查看用量、缓存命中及估算费用。每日预算支持多个条件组合，空条件匹配全部，请求须同时符合所有命中的规则。日期采用服务器本地时间。
3. 对话按输入及最大输出预留可用额度，必要时缩小输出上限。启用费用预算时请先填写相应模型的价格。启用预算或密钥上限时批处理会整批预留，成功取回结果和错误文件后一次性结算、释放预留。统计按成功条目计数，单列用量未知的请求。用量账本 `usage.sqlite3` 与正文日志分开保存，清空调用日志不会重置额度。

已有的 `ai_companion` 插件预算会合并计算当天历史用量和当前预留，包含主任务，以及审核、降级回复、上下文压缩、主动消息、后台学习、反思、黑话和风格合并。只限制主任务可将 `task` 设为 `main`。只限制审核可用 `plugin=ai_companion` 和 `task=review`，旧写法 `plugin=ai_companion_review` 仍然有效。未拆分任务的调用计在 `main`。

费用是按上游已报告的 Token 和自设单价计算的估算。未报告的用量、音频时长、按次计费、供应商折扣和第三方附加费用无法完整计算。预算用于限制本模块后续请求，不能代替服务商账户的硬限额。并发与排队在当前服务进程内协调。

### 原生结构化输出

从 1.8.0 起，`service.supports_structured_output` 为 `True`。`complete()` 和 `stream_complete()` 接受同一套参数。下面的示例让模型同时返回正文和三条接话选项。

```python
schema = {
    'type': 'object',
    'properties': {
        'reply': {'type': 'string', 'description': '直接回复用户的正文'},
        'suggestions': {
            'type': 'array', 'items': {'type': 'string'},
            'minItems': 3, 'maxItems': 3,
            'description': '用用户的口吻写三条不同的接话短句，每条最多 20 个字符',
        },
    },
    'required': ['reply', 'suggestions'],
    'additionalProperties': False,
}
messages = [{'role': 'user', 'content': '周末适合去哪里散步？'}]
options = dict(response_schema=schema, response_text_field='reply')

# 普通调用
result = await service.complete(messages, **options)
reply = result['text']
suggestions = result['structured']['suggestions']
```

使用流式接口时，用下面的循环代替普通调用。

```python
async for event in service.stream_complete(messages, **options):
    if event['type'] == 'delta':
        print(event['text'], end='', flush=True)
    elif event['type'] == 'text_done':
        print()  # 正文已结束，继续读取同一条流
    elif event['type'] == 'done':
        suggestions = event['structured']['suggestions']
```

- `response_schema` 是描述顶层对象的 JSON Schema。模块为 Chat Completions 设置 `response_format`，为 Responses 设置 `text.format`，为 Gemini 原生接口设置 `generationConfig.responseMimeType` 和 `responseJsonSchema`。请选用支持相应 Schema 关键字的模型。[OpenAI 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs) · [Gemini 生成接口](https://ai.google.dev/api/generate-content)
- `response_text_field` 指定一个顶层字符串字段。设定后，`text` 和流式 `delta` 只包含该字段的解码文本。省略时返回 JSON 文本。完整对象通过校验后才出现在普通结果或流式 `done` 的 `structured` 字段中。仅收到 `text_done` 时，其余字段仍可能被截断。
- 默认严格校验。允许仅返回正文时，可设 `allow_text_fallback=True`，并用 `result.get('structured')` 判断是否有完整结果。若接口明确拒绝结构化参数，模块会在剩余时间内去掉该参数重试一次。单独拒绝结构化输出时会保存能力结论，主动检测成功可恢复。只有同时使用工具时才出现的不兼容单独记在内存中，保存配置后重试。若接口直接返回纯文本，或在完整正文后截断其他字段，则保留正文，不补发推荐请求。

### 推理强度与模型加速

从 1.7.0 起，在「概览 → 全局运行策略」选择推理强度和模型加速，点击「保存概览」。推理强度默认跟随模型（`auto`），模型加速默认关闭。已保存的档位保持不变。要单独调整一个接口，进入「模型服务 → 展开 → 高级设置」，修改后点击「保存接口」。

- **推理强度**可选跟随模型（`auto`）、关闭（`none`）、`minimal`、`low`、`medium`、`high`、`xhigh` 和 `max`。`auto` 省略思考参数。必须思考的模型在选择关闭时使用最低可选档位。提高强度可能增加延迟和消耗，推理 token 也可能占用输出预算。
- **模型加速**可选标准（`default`）、Fast（`priority`）和 Ultra（`ultrafast`）。加速可能额外收费，与接口排序独立。标准档对 OpenAI 官方接口显式请求标准速度，普通兼容站不发送加速参数。Ultra 仅用于 GPT-6 Astra、6.1 Sol、6.2 Astra 和 6.2 Sol。其他支持加速的模型（含 6.3 Astra）尝试 Fast，实际速度和计费由服务商决定。[Fast](https://developers.openai.com/api/docs/guides/fast-mode) · [Ultra](https://developers.openai.com/api/docs/guides/ultrafast-mode) · [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra)

| 接口或模型 | 档位处理 |
| --- | --- |
| [OpenAI GPT-5、GPT-6、o 系列](https://developers.openai.com/api/docs/guides/reasoning) | Chat Completions 使用 `reasoning_effort`，Responses 使用 `reasoning.effort`。按版本限制可用范围。GPT-6.3 Astra 的最高档在 Responses 为 `max`，Chat 为 `xhigh`。 |
| [DeepSeek Flash、V4](https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/) | 支持关闭、低、高、最高。`minimal` 对应 `low`，`medium` 和 `xhigh` 对应 `high`。Chat 使用 `thinking.type` 和强度参数，Responses 仅用 `reasoning.effort`。 |
| [智谱 GLM](https://docs.z.ai/api-reference/llm/chat-completion) | 4.5–4.7、5 和 5.1 只控制思考开关。5.2 的 `none` 和 `minimal` 关闭思考，其余为高或最高。5.3 和 5.4 始终思考，选低、高或最高。5.2–5.4 的 `medium` 对应 `high`，`xhigh` 对应 `max`。 |
| [Gemini](https://ai.google.dev/gemini-api/docs/openai) | 原生接口对 2.5 使用思考预算，对支持的 3 和 4 系列使用思考等级。OpenAI 兼容接口使用 `reasoning_effort`。支持加速的型号使用 Priority。 |
| [千问](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions)、[Kimi](https://platform.kimi.com/docs/api/models-overview)、[Grok](https://docs.x.ai/developers/model-capabilities/text/reasoning)、[MiniMax](https://platform.minimax.io/docs/api-reference/text-openai-api) | 识别部分型号的开关和强度。例如 Qwen3.5 Plus 和 Kimi K2.6 使用开关，Qwen3.8 Max、Kimi K3、Grok 4.7、MiniMax M4 使用分级强度。 |

接口类型选择「OpenAI 兼容 / 中转」时，请保留原始模型名。服务会识别带厂商前缀的模型名，并按 [OpenRouter](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)、百炼和[硅基流动](https://docs.siliconflow.cn/docs/api/chat-completions-post)的域名适配参数。在百炼和硅基流动，对使用 `thinking_budget` 的千问混合思考模型，模块将从 `minimal` 到 `max` 的六档分别换算为 512、1024、4096、8192、16384、32768 token。

普通兼容接口无法识别型号时跳过新增参数。模型自动切换后重新计算档位。上游返回 HTTP 400 或 422 并指明不支持的参数时，服务会移除对应参数再尝试，不会重新执行已完成的工具。图片生成、审核和批量测活不使用这两个设置。

插件可在 `complete()`、`stream_complete()` 和 `run_agent()` 中单独指定 `reasoning_effort` 和 `service_tier`。调用参数优先于接口设置，接口的空值继承概览设置。例如只对本次调用提高推理强度，并保持标准速度。

```python
result = await service.complete(
    messages=[{'role': 'user', 'content': '检查这份计划是否遗漏了依赖项。'}],
    reasoning_effort='high',
    service_tier='default',
)
```

### 交互请求的等待时间

调用 `complete(..., model_timeout=30)` 或 `stream_complete(..., model_timeout=30)` 可为本次调用的所有模型请求设置合计等待秒数。默认不设置，沿用每次请求的 `request_timeout`。工具执行时间独立计算。启用自动切换、未指定模型且有备选时，首个候选在正文出现前最多等待剩余时间的 45%，上限 12 秒。首段正文送出后可用完整的剩余时间。已送出的正文和已执行的工具不会因故障切换而重放。限时调用最多尝试两个实际请求的模型候选。全部密钥冷却的接口会被跳过。超时、连接失败、HTTP 429 或 5xx 的候选会在此类自动选择中降序 60 秒。

普通 Chat 流需要正常的结束原因或 `[DONE]`，Responses 流需要结束事件。收到 `done` 后可以立即关闭流，届时本轮运行状态和日志已更新。断流或无效分片会报告失败，上游在中断前报告的用量仍计入账本。

流式和普通回复都检查模型结束原因。输出正文被截断时报告失败，截断的工具调用和同轮重复的工具调用 ID 不会进入执行阶段。启用结构化正文降级时，若正文已闭合、仅后续字段达到长度限制，仍会保留正文，缺失的推荐不会另发请求。

聊天和流式请求复用 HTTP 连接，认证头逐次传入，不保存 Cookie。原生工具调用失败且接口明确表示不支持工具参数时，才附加 XML 兼容说明。

`session_id` 用于运行标识、中断和日志关联；不会自动加载或保存聊天历史。不同业务与用户应使用不同 ID。默认情况下，同一 ID 的新调用会中断仍在运行的旧调用。

## 工具调用

调用级工具随本次请求提供：

```python
tools = [{
    'type': 'function',
    'function': {
        'name': 'query_status',
        'description': '查询当前状态',
        'parameters': {
            'type': 'object', 'properties': {}, 'additionalProperties': False,
        },
    },
}]

async def handle_tool(name, arguments):
    if name == 'query_status':
        return {'enabled': True}
    return {'ok': False, 'error': '未知工具'}

result = await service.complete(
    messages=[{'role': 'user', 'content': '现在状态如何？'}],
    tools=tools,
    tool_handler=handle_tool,
    consumer_plugin='my_plugin',
    max_tool_rounds=3,
    tool_timeout=30,
)
```

需要长时间执行工具的调用方可在 `complete` 或 `run_agent` 中传入 `continuous_tools=True`，可选 `on_context_compact` 同步回调接收压缩次数、前后估算 token 数以及是否由模型拒绝触发。此模式独立管理本次请求的上下文，忽略固定工具轮数，使用 `context.max_tokens` 和 `context.keep_recent_ratio` 控制预压缩。设为 0 的上下文预算仅在模型报告超限时触发压缩。压缩不重复执行工具。调用方仍应提供取消入口。默认模式保持原有策略。

跨请求使用的工具可以注册到该服务实例：

```python
service.register_plugin_tools('my_plugin', tools, handle_tool)
result = await service.complete(
    messages=[{'role': 'user', 'content': '查询状态'}],
    consumer_plugin='my_plugin',
)
# 插件卸载时注销；中央服务重载后需要重新注册。
service.unregister_plugin_tools('my_plugin')
```

- 插件注册的私有工具只会注入相同 `consumer_plugin` 的请求，不上报公用工具目录或面板；每个服务实例独立管理。
- 直接传入绑定方法作为 `handler` 即可，无需继承中央插件基类。
- 同名调用级工具优先于注册工具；模型只能执行本次请求中公开的工具。
- `include_plugin_tools=False` 可关闭注册工具注入。
- `execute_tools=False` 只生成并返回 `tool_calls`，不会执行工具。
- `tool_timeout` 默认 120 秒；超时终止本次调用，不触发模型故障切换重复执行工具。同步处理器应保持快速，耗时工作需提供可取消的异步处理器。
- `result['tool_events']` 包含真实工具调用的名称、ID、参数和结果。

## 公用 Agent 工具

面板「Agent 工具」独立管理中央公用库：

- **下载**：选择内置的当前时间、文本统计工具，或填写工具 JSON 的公网 HTTPS 直接下载地址。也可导入本地 JSON。
- **配置**：编辑名称、用途说明、参数 Schema、Python 代码和本地配置，可限制适用接口及模型名称。
- **AI 创作**：选择已有模型，描述需求，服务调用模型生成代码并自动保存；生成过程不执行工具，也不注入现有公用或私有工具。
- **启停与试运行**：新下载、导入和 AI 创建的工具默认停用。保存后可使用参数 JSON 试运行，再决定是否启用。
- **分享**：导出 JSON 会清空本地配置并关闭启用状态，避免将配置中的凭据一起分享。导入或下载也会清空来源包配置。

工具保存在模块数据目录的 `public_tools/<id>.json`，重启后继续加载。ID 不可修改；手动新建不会覆盖同名工具，AI 未指定 ID 时自动为同名结果追加后缀。读取失败的文件会在面板列出，其他工具仍可用。

### 插件请求 AI 创建公用工具

插件直接调用 `service.create_public_tool()` 即可，无需注册私有工具、上报回调函数或调用 Web 面板：

```python
from modules.ai_llm import get_service

async def create_shared_date_tool():
    service = get_service()
    if service is None or not service.available():
        raise RuntimeError('请先安装、启用并配置 AI LLM 服务')

    tool = await service.create_public_tool(
        '制作日期差工具：输入 YYYY-MM-DD 日期，返回它与今天相差的天数，过去为负、未来为正。',
        consumer_plugin='my_plugin',  # 创建来源与模型调用日志归属
        tool_id='date_distance',      # 可选：指定新工具 ID，已存在时明确报错
        provider_id='', model='',     # 可选：创作接口和模型；留空按中央优先级选择
    )
    return {
        'id': tool['id'],
        'function_name': tool['function_name'],  # tool_date_distance
        'enabled': tool['enabled'],             # False，尚未执行或自动启用
    }
```

生成结果会立即写入中央 `public_tools/` 并显示在「Agent 工具」页，面板标记“AI 创建 · 插件：my_plugin”。启用后，其他插件可以通过 `model_tool_definitions([tool['id']])` 和 `call_model_tool()` 选择、调用它；发起插件的私有工具仍不会进入公用库。

- `consumer_plugin`：发起插件名称，用于来源记录与调用日志，不会因此注入该插件的私有工具。
- `tool_id`：可选，指定时不覆盖已存在的 ID；未指定时使用 AI 生成的 ID，同名自动添加 `_2`、`_3` 等后缀，多插件并发创建也不会覆盖。
- `provider_id`、`model`：仅决定使用哪个模型创作工具。
- `provider_ids`、`models`：可选字符串数组，限制成品工具适用的接口和模型；默认不限，与创作模型选择独立。
- 返回值是已保存的完整工具定义，额外含 `key`、`function_name`；`origin` 记录创建插件、实际创作接口/模型和时间，重启及编辑后仍保留。
- 代码和 Schema 校验失败时抛出 `ValueError`；模型调用失败按 `complete()` 的错误约定抛出，已有工具不受影响。

同一能力也可经已鉴权的 `POST /api/ext/ai-service/agent-tools/create` 调用，请求字段与上述参数一致，需求字段为 `requirement`。

工具格式：

```json
{
  "id": "echo",
  "name": "回声",
  "description": "返回输入文字",
  "parameters": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
  "code": "def run(arguments, config):\n    return arguments[\"text\"]\n",
  "config": {},
  "enabled": false,
  "timeout": 30,
  "provider_ids": [],
  "models": []
}
```

`run(arguments, config)` 支持同步或异步函数，返回值必须可 JSON 序列化。参数按 JSON Schema 校验；Schema 支持内部引用，不加载远程引用。模块通过 `requirements.txt` 声明 `jsonschema` 依赖，框架启用模块时安装。

每次执行使用独立 Python 进程，最多并行 4 个，超时 1–120 秒，输入和输出各限制 512KB；取消和卸载会清理运行进程。独立进程用于生命周期管理，**不是系统沙箱**，工具仍拥有机器人进程对应用户的文件和网络权限，只应启用可信代码。本地配置不会出现在工具目录或发送给模型的参数定义中；工具自身的返回值和错误仍会回填给模型，因此代码应避免返回敏感配置。

`run_agent()` 默认注入已启用、适用于当前实际接口与模型的公用工具：

```python
result = await service.run_agent(messages=messages, consumer_plugin='my_plugin')
# 普通 complete() 保持按需；显式启用公用工具：
result = await service.complete(messages=messages, enable_public_tools=True)
# 只允许所选公用工具，并按当前实际接口和模型再次筛选
result = await service.complete(messages=messages, enable_public_tools=True, public_tool_ids=['echo'])
```

业务插件也可以只选择所需公用工具。聊天陪伴的原有公用工具选择页已接通：

```python
definitions = service.model_tool_definitions(['echo'], context={'provider_id': 'my-provider', 'model': 'my-model'})
result = await service.call_model_tool('tool_echo', {'text': '你好'}, context={'provider_id': 'my-provider', 'model': 'my-model'})
```

`model_tool_catalog()` 仅返回公用工具，绝不返回插件私有注册。公用工具的函数名统一为 `tool_<id>`；调用级工具和插件私有工具同名时优先使用它们。模型故障切换时重新筛选适用的公用工具。

## Skills 与 MCP

面板管理 Skills 和 MCP，但普通 `complete()` 不会自动注入它们。需要时使用：

```python
result = await service.run_agent(
    messages=[{'role': 'user', 'content': '完成这项任务'}],
    consumer_plugin='my_plugin',
    runtime_capabilities=['skill', 'mcp'],
)
```

`run_agent()` 是启用中央运行工具的便捷入口；不管理插件生命周期、不创建平台消息、不定时运行。Skills 支持上传 UTF-8 `SKILL.md` 或包含单个 `SKILL.md` 的 ZIP。MCP 只接受公网 HTTPS 地址，受请求超时与网络地址检查限制。

## 流式输出

```python
async for event in service.stream_complete(
    messages=[{'role': 'user', 'content': '你好'}],
    session_id='my_plugin:user-1',
    consumer_plugin='my_plugin',
    model_timeout=30,
    prepare_context=False,
):
    if event.get('type') == 'delta':
        yield event['text']
    elif event.get('type') == 'done':
        usage = event.get('usage', {})
```

从 1.9.0 起，`service.supports_tool_stream` 为真时，流式入口也支持 `tools`、`tool_handler`、`max_tool_rounds`、`tool_timeout` 及插件、运行时和公用工具。可以同时传入上面的结构化输出参数。

从 2.0.0 起，若 `service.supports_parallel_tools` 为真，调用方可以传 `parallel_tool_names=['read_weather', 'read_calendar']` 声明确认可并行的只读工具。只有本次调用方提供、列入名单且在同一轮连续出现的工具才会并发执行。其余操作保持串行。结果按原调用顺序回填。异步只读函数可以并发等待，同步函数仍运行在原执行线程中。

```python
async for event in service.stream_complete(
    messages, **options, tools=tools, tool_handler=handle_tool,
    consumer_plugin='my_plugin', model_timeout=30,
):
    if event['type'] in ('tool_start', 'tool_end'):
        show_progress(event['name'], event['type'], event.get('ok'))
    elif event['type'] == 'delta':
        show_text(event['text'])
    elif event['type'] == 'done':
        usage = event['usage']
        suggestions = event.get('structured', {}).get('suggestions', [])
```

中央服务接收 Chat Completions 的工具分片、Responses 的函数调用事件及 Gemini 流里的完整函数调用。每轮结束后验证调用再执行，工具进度事件只提供名称、跟踪 ID 和执行状态。结构化正文可实时发送。没有结构化正文字段且启用了工具时，每轮要先确认没有工具调用再发送文字，避免把中间草稿展示给用户。接口明确拒绝流式时可改用普通请求。启用全文审核的陪伴插件会先完成审核再投递。

`model_timeout` 限制等待模型的累计秒数，工具执行另受 `tool_timeout` 限制。设置正值并允许自动切换时最多尝试两个模型。工具续问会产生新的模型请求，正文与推荐由最终回复一起返回，不额外请求推荐。

### 调用日志与用量

「概览」的「记录调用正文」默认关闭。关闭并保存或以关闭状态载入时，会清除已有调用日志中的正文、结构化字段和工具参数、结果。此操作不会删除业务插件自己的聊天记录。日志详情包含各轮请求及整次调用的用量。总计只累加上游实际返回的用量，未上报的部分无法计入。

## 职责精简与升级

已移除中央人格/会话存储、Cron 调度、平台消息组件、兼容插件加载器、配置存储、命令/权限/事件占位装饰器及 `service.api` / `activate_plugin()`。模块不创建或接管 `astrbot` 命名空间，也不依赖 AstrBot。

人格、上下文持久化、用户记忆和主动问候由聊天陪伴等业务插件负责；AstrBot 适配由独立的基座插件负责。原有 `complete()`、`stream_complete()`、`run_agent()` 和原生工具注册保留。

旧 `persona`、`cron_jobs` 设置不再生效，保存新配置前会在数据目录归档为 `retired_features.json`，便于迁移；既有 `ai_service.db` 与 `plugin_configs` 文件不会删除或修改。旧计划任务不会继续运行。使用已移除接口的第三方插件需要迁移到原生调用，移除的关键字参数会明确报错。

## 简化接口设置

接口卡片和模型列表默认收起，进入接口页时重新收起。展开后只显示名称、类型、URL、API Key 和优先级；默认按模型优先级自动选择模型。

模型列表、对话、生图和图片编辑路径由接口类型自动适配，例如 Responses 使用 `/responses`，Gemini 原生使用 `/models/{model}:generateContent`。高级设置中的路径留空表示自动；只有非标准服务需要自定义。获取模型失败时可以在高级设置中手动添加模型或指定模型。

进入接口页时会尝试查询兼容中转的额度余额，使用同一接口地址和 Key，不发送模型请求。成功结果缓存 5 分钟，不支持或无权限时隐藏余额并缓存 1 小时，避免反复查询；高级设置可关闭自动查询。该数值是服务商计费接口返回的额度余额，不保证等于网站钱包现金余额。

计费格式依据 [New API 账户计费面板文档](https://doc.newapi.pro/api/fei-account-billing-panel/)：`hard_limit_usd - total_usage / 100`。不要求填写管理员令牌，也不为不支持的接口推算余额。
