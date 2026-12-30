# 中央 AI 原生接口

中央服务按插件的显式调用发起请求。仅配置模型、列出知识库或查看本地批处理列表不会产生模型调用。

## 接口和模型选择

在模块面板为每项能力选择已启用的接口和模型。对应配置为 `native.<功能>.provider_id`、`model`、`path`，语音合成还可设置 `native.tts.voice`。调用时传入的非空 `provider_id` 和 `model` 分别优先。未指定接口时使用当前活动接口。不同能力可以使用不同的供应商。

路径以一个 `/` 开头，拼接到接口基础 URL 后面，不能包含域名、查询串或相对跳转。例如基础 URL 为 `https://api.openai.com/v1` 时，向量路径填 `/embeddings`。以下默认值只在显式调用时生效。中转服务需要实际支持所选协议、路径和模型。

| 功能 | OpenAI 或兼容接口的默认路径及模型 | Gemini 原生接口 |
| --- | --- | --- |
| `embeddings` | `/embeddings`，`text-embedding-3-small` | `batchEmbedContents`，`gemini-embedding-2` |
| `rerank` | `/rerank`，`rerank-v3.5`，需要 Cohere 兼容服务 | 另选重排接口 |
| `asr` | `/audio/transcriptions`，`gpt-4o-mini-transcribe` | `generateContent`，使用接口模型转录 |
| `tts` | `/audio/speech`，`gpt-4o-mini-tts`，默认音色 `alloy` | `generateContent`，`gemini-2.5-flash-preview-tts`，默认音色 `Kore` |
| `search` | `/responses`，`gpt-4.1-mini` | `generateContent`，使用接口模型 |
| `file` | `/responses`，`gpt-4.1-mini`，音频需选支持音频输入的模型 | `generateContent`，使用接口模型 |
| `batch` | `/batches`，使用接口模型，还需支持同一基础 URL 下的 `/files` | 本模块仅适配 OpenAI Batch 协议 |

Gemini 基础 URL 示例为 `https://generativelanguage.googleapis.com/v1beta`，默认路径为 `/models/{model}:generateContent` 或 `/models/{model}:batchEmbedContents`。模型名填写不带 `models/` 的名称。

## 插件调用

`consumer_plugin` 使用插件自己的固定标识，供资源归属、限流和用量统计使用。中央服务信任进程内的插件代码。请勿将这个参数或管理员操作直接开放给聊天用户。所有示例均在异步函数中执行。

```python
from modules.ai_llm import get_service

ai = get_service()
if not getattr(ai, "supports_native_ai", False):
    raise RuntimeError("请启用支持原生能力的中央 AI 模块")

plugin = "my_plugin"
texts = ["每周六有读书会", "每周一闭馆"]
vectors = await ai.embeddings(texts, consumer_plugin=plugin)
first_vector = vectors["embeddings"][0]
ranked = await ai.rerank("什么时候闭馆", texts, top_n=1, consumer_plugin=plugin)
best = ranked["results"][0]  # index、score、text
```

向量输入可以是一个字符串或 1 至 512 个字符串。服务按每组最多 64 条提交，按输入顺序返回 `embeddings` 和 `dimensions`。重排接受 1 至 1000 条候选文档，`index` 从 0 开始。参见 [OpenAI 向量接口](https://developers.openai.com/api/docs/guides/embeddings)、[Gemini 向量接口](https://ai.google.dev/gemini-api/docs/embeddings)和 [Cohere 重排接口](https://docs.cohere.com/reference/rerank)。

## 持久化知识库

```python
await ai.rag_import(
    "library",
    [{"id": "hours", "text": "每周一闭馆", "metadata": {"source": "馆内公告"}}],
    consumer_plugin="library_admin",
)
await ai.rag_share("library", consumer_plugin="library_admin", shared=True)
hits = await ai.rag_query(
    "library", "周一能借书吗", owner="library_admin",
    consumer_plugin="my_plugin", top_k=4, rerank=True,
)
for item in hits["results"]:
    print(item["id"], item["part"], item["score"], item["text"], item["metadata"])
```

- 新建集合默认私有，`rag_import` 的 `shared` 仅在新建时生效。追加或替换文档会保留当前共享设置。`owner` 和集合名共同确定一个知识库。共享后其他插件可以查询，修改和删除仍按所有者标识执行。修改共享开关请调用 `rag_share`，例如 `rag_share(..., shared=False)` 可撤销共享。
- 向已有集合追加文档时，若向量计算期间删除了集合或重建了同名集合，本次追加会中止。请先核对目标集合，再重新导入。
- 导入接受纯文本列表，或包含 `text`、可选 `id` 和 `metadata` 的对象列表。相同 ID 替换旧文档，未提供时生成 ID 并在 `document_ids` 返回。每次 1 至 256 份，每份不超过 10 万字符，按 1800 字符切片，一次最多 512 片。文件须先提取文本。
- 查询使用建库时的向量接口和模型。服务在本地计算余弦相似度，每份文档保留最相关的一片。`top_k` 可取 1 至 50，开启 `rerank` 时对最多 `3 × top_k` 条候选调用重排接口，返回的 `score` 为重排得分。可通过 `rerank_provider_id`、`rerank_model` 单独指定重排服务。
- `await ai.rag_list(consumer_plugin=plugin)` 返回自身及所有共享的 `collections`。`await ai.rag_delete("library", consumer_plugin="library_admin", document_ids=["hours"])` 删除指定文档，省略 `document_ids` 会删除整个集合。
- 模块数据目录下的 `native.sqlite3` 持久化文本片段、元数据、向量以及批处理任务归属。关闭调用日志正文不会删除知识库。导入和查询会向向量服务发送相应文本，启用重排还会向重排服务发送查询和候选片段。请根据数据权限选择接口和共享范围。

## 语音、联网搜索和文件理解

```python
transcript = await ai.transcribe(audio_bytes, filename="voice.wav", language="zh", consumer_plugin=plugin)
speech = await ai.synthesize(transcript["text"], consumer_plugin=plugin)
audio_bytes = speech["audio"]  # 同时返回 content_type、format、voice
search = await ai.web_search("本周的天文观测活动", consumer_plugin=plugin)
summary = await ai.understand_file(pdf_bytes, filename="guide.pdf", prompt="提炼开放时间", consumer_plugin=plugin)
```

- `transcribe` 接受最多 25 MiB 的录音字节，返回 `text`。WAV、MP3、MPGA、MPEG、M4A、OGG、FLAC 和 WebM 的音频类型按扩展名统一判定。上传沿用校验结果，不受系统注册表影响。具体编解码器仍需服务商支持。调用方须将服务商不支持的 QQ Silk、AMR 等音频预先转成 WAV 等支持的格式。[OpenAI 语音识别](https://developers.openai.com/api/docs/guides/speech-to-text)
- `synthesize` 最多接受 4096 字符，支持按角色传 `voice` 覆盖统一音色。`instructions` 和 `response_format` 需符合所选模型要求。OpenAI 默认 MP3，Gemini 提供 PCM 或封装成 WAV，默认 WAV。[OpenAI 语音合成](https://developers.openai.com/api/docs/guides/text-to-speech)、[Gemini 语音合成](https://ai.google.dev/gemini-api/docs/speech-generation)
- `web_search` 使用 OpenAI Responses 内建搜索或 Gemini Google 搜索。结果含 `text` 和 `sources`，每项含 `url`、`title`。缺少可用来源时抛出异常。请向用户展示来源并遵守所用服务商的引用要求。[OpenAI 搜索](https://developers.openai.com/api/docs/guides/tools-web-search)、[Gemini 搜索](https://ai.google.dev/gemini-api/docs/google-search)
- `understand_file` 将文件字节内联发给所选模型并返回 `text`。模块上限为 20 MiB，服务商的请求大小限制还可能包含 Base64 编码开销。请提供带正确扩展名的文件名，并确认模型支持所需的 PDF、文档、图片或音频格式。[OpenAI 文件输入](https://developers.openai.com/api/docs/guides/file-inputs)、[音频输入](https://developers.openai.com/api/docs/guides/audio-understanding)、[Gemini 文档理解](https://ai.google.dev/gemini-api/docs/document-processing)

## 上游批处理

```python
job = await ai.batch_submit([
    {"custom_id": "summary-1", "messages": [{"role": "user", "content": "概括下面的会议记录……"}]},
    {"custom_id": "tag-2", "messages": [{"role": "user", "content": "为下文选择一个主题标签……"}]},
], consumer_plugin=plugin)

# 保存 job["id"]，交给后台定时任务查询
status = await ai.batch_status(job["id"], consumer_plugin=plugin)
if status["status"] in {"completed", "expired", "cancelled", "failed"}:
    data = await ai.batch_results(job["id"], consumer_plugin=plugin)
    for row in data["results"]:
        print(row["custom_id"], row["error"] or row["text"])
```

服务将请求写成 JSONL，通过 Files 上传后提交 `/v1/chat/completions` 批任务，处理窗口为 24 小时。每批 1 至 10000 条且不超过 32 MiB，使用同一模型，禁止流式。行编号 `custom_id` 须唯一，省略时使用从 0 起的字符串序号。结果顺序可能改变，请按编号关联。文件留存由上游服务管理。[OpenAI Batch API](https://developers.openai.com/api/docs/guides/batch)

`batch_list(consumer_plugin=plugin)` 返回本地 `batches` 和上次同步状态。`batch_status` 刷新远端状态，`batch_cancel` 请求取消，`batch_results` 读取成功和错误文件，尚未终结时返回空列表。每个结果文件最多 128 MiB。任务归属、原接口、模型和密钥标识会持久化，重启后凭相同插件标识和任务 ID 继续操作。请在任务完成前保留原接口和密钥。管理端可省略 `rag_list` 和 `batch_list` 的 `consumer_plugin` 查看全部。

### 取回与结算

- 完成、过期、取消和失败的批次都可能包含成功项。读取 `results` 后按 `custom_id` 使用已有答案，主动取消后不要自动重提。较早发出的查询晚于取消返回，也不会覆盖终态。任务级错误保存在 `errors` 数组中，含错误代码 `code` 和可选行号 `line`，未生成结果文件时也可查看。
- 上游的 `canceled` 统一返回 `cancelled`。若服务商通过 `request_counts.completed` 报告了成功条数，结果文件须至少包含相应数量的成功记录，混排的错误行单独计算。上游省略该字段时，无法仅凭正常结束的一行 JSON 判断后续是否缺行。
- 缺少预期结果文件、下载失败或校验未通过时，任务继续占用预留额度并显示「待取回结算」。请对原任务再次调用 `batch_results`，无需重发请求。所有文件就绪后，同一事务内写入文件收据、统计用量并释放预留。重复取回同一任务不会重复结算。`settled` 表示本地结算状态。
- 没有文件时，服务商明确报告全部请求失败的任务会释放预留。失败、取消或过期且未报告成功条目的任务也会直接释放预留。
- 若配置费用预算，请求发出时按普通输入价和缓存输入价中较高的一项预留，收到用量后按实际命中数结算。纯输入模型无需设置输出单价。
- 统计以成功请求为单位。命中缓存的每条请求各计一次，未返回用量的成功项仍计入请求数并单列在 `unknown_usage`。Token 和估算费用仅反映可从服务商响应还原的部分。升级前的聚合数据不反推缺失条数。

### 扩展接口改动和历史数据

知识库和批次保存创建时的接口标识、模型、相对路径，批次另存密钥标识。更换默认扩展能力不会修改已有资源。请保留原接口的基础 URL、模型和批任务使用的密钥。

升级时自动补齐 SQLite 字段。旧记录没有路径时，若当前扩展配置仍指向原接口，会使用其配置路径，否则尝试该协议的默认路径。首次成功访问后自动绑定。若历史资源使用了非默认路径，升级后请先恢复原扩展配置，在知识库执行一次检索，或查询一次历史批任务，再切换默认接口。

## 开发者如何增加一种原生能力

插件仍通过 `get_service()` 调用原有方法。`app/native.py` 负责组合 `NativeMixin` 和保留原有导入入口。各能力共用同一个 `AIService` 实例、连接池和账本。

| 文件 | 职责 |
| --- | --- |
| `app/native_features/catalog.py` | 声明操作名称、协议默认路径、模型和结算时机。`NATIVE_FIELDS` 从声明自动生成，配置校验与路由共用。 |
| `app/native_features/client.py` | 解析实际接口和模型，统一发送请求、检查响应、记录用量。 |
| `app/native_features/payloads.py` | 复用文本校验、文件封装、Gemini 消息、生成结果与用量解析。 |
| `app/native_features/retrieval.py` | 向量、重排和 RAG。知识库的本地事务由 `app/native_store.py` 负责。 |
| `app/native_features/speech.py` | 转写和语音合成，包括 PCM 到 WAV 的封装。 |
| `app/native_features/generation.py` | 联网搜索和文件理解。 |
| `app/native_features/batch.py` | 批处理协议、远端任务生命周期及取回结果时结算用量。 |

1. 直接调用上游的新能力，在 `NATIVE_CAPABILITIES` 中添加一个配置名和 `NativeCapability`。`Endpoint` 的模型名留空会沿用接口模型。未提供 `gemini` 端点时，选择 Gemini 将收到明确错误。仅组合已有能力的功能可以复用现有操作，例如 RAG 调用 `embeddings` 和 `rerank`。
2. 在对应领域实现异步方法。先用 `self._route(操作名, consumer_plugin, provider_id, model)` 解析配置，再通过 `await self._native_call(route, json=body)` 发送请求。使用 `route.result(...)` 保留接口和模型信息。若新增独立领域，创建继承 `NativeClient` 的类并加入 `NativeMixin` 的基类列表，无需改动 `AIService` 的构造过程。
3. 默认在读取响应时记录用量。只有像批处理这样需要延后结算的接口才设置 `deferred_usage=True`。这类操作需在传输层释放预留前通过 `on_json` 登记任务，并在结果到达时按唯一回执记账。
4. 设置 `NativeCapability.label` 后，面板自动展示新能力、对应协议的默认模型和请求路径。若涉及音色等额外字段、特殊预算规则或管理接口，请补充对应表单、配置规范化、额度处理或管理路由。

在模块仓库根目录安装模块依赖并将 ElainaBot v2 框架根目录加入 `PYTHONPATH` 后，运行 `python -m unittest -v ai_llm.tests.test_native_architecture`。测试使用临时目录和本机模拟服务，无需模型密钥。
