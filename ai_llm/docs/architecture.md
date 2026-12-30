# 中央 AI 模块扩展指南

业务插件通过框架取得 `AIService`，继续调用 `complete`、`stream_complete`、`run_agent` 等已有方法。设置、模型状态、连接池、账本和审计由同一个服务实例持有。插件只需管理自身的会话、提示词、工具和投递方式。

## 从哪里开始

| 想做的改动 | 主要文件 | 需要保持的约定 |
| --- | --- | --- |
| 新增兼容接口或聊天协议 | [服务商目录](../app/providers/__init__.py)、[聊天协议](../app/providers/chat.py) | 统一使用内部 Chat 消息。把服务商差异放进协议适配器。 |
| 调整模型选择或能力探测 | [模型管理](../app/models.py)、[路由规则](../app/routing.py) | 未知能力可以尝试。请求中的显式选择、任务偏好和健康状态分别处理。 |
| 修改结构化正文或流事件 | [输出处理](../app/chat/output.py)、[结构化解码](../app/structured.py)、[流帧读取](../app/providers/stream.py) | 正文增量由 `delta` 提供，`text_done` 表示正文字段闭合，完整对象由 `done.structured` 提供。 |
| 调整工具的来源、优先级和执行策略 | [工具分发](../app/chat/dispatch.py)、[工具轮次](../app/chat/turn.py) | 同名工具的声明和处理器始终来自同一个来源。已经执行工具或发出可见文字后不能重新播放请求。 |
| 调整预算、限流、用量或 Token 计算 | [传输](../app/transport.py)、[用量](../app/accounting.py)、[计数](../app/tokens.py) | 用统一的请求管理逻辑。跨协议换算时保留估算标记。 |
| 新增语音、检索、文件等原生能力 | [原生能力清单](../app/native_features/catalog.py)、[分域说明](native.md) | 声明默认路径、模型及支持的协议。配置和面板从声明派生。 |
| 新增管理 API | [模块入口](../main.py)、[扩展管理](../app/admin.py) | 在对应的路由清单登记一次。启动与卸载共用清单。 |

## 请求经过哪些组件

1. [服务入口](../app/service.py) 创建运行时，读写配置并提供统一调用入口。[配置规范化](../app/configuration.py) 可以独立用于初始化和旧配置迁移。
2. [会话编排](../app/chat/session.py) 准备上下文、选择候选、绑定本轮工具并管理审计。调用级工具、插件私有工具、运行时工具和公用工具依次匹配。切换候选时重新按接口和模型选择公用工具。
3. [聊天客户端](../app/chat/client.py) 处理单一候选的请求和参数兼容。[协议适配器](../app/providers/) 负责转换请求、解析整包和流事件。每次请求单独持有工具分片与结构化解码状态。
4. 普通工具调用与流式工具调用共用 [工具轮次](../app/chat/turn.py)。只有被调用方明确列为可独立执行的只读工具才允许并行，其余工具形成顺序边界。
5. 聊天陪伴插件在同一轮生成正文与推荐。流式调用方收到 `text_done` 后可以刷新正文，仍需继续消费到 `done` 才能读取推荐与用量。

## 新增一个服务商

对于使用 Chat Completions 的接口，在 `app/providers/__init__.py` 的 `PROVIDERS` 中增加一项即可。下例为本地开发占位配置。

```python
'local_chat': ProviderSpec('本地聊天', 'http://127.0.0.1:8181/v1', stream_usage=True),
```

`stream_usage=True` 适用于支持 `stream_options.include_usage` 的接口。模块重新加载后，配置校验和面板的接口选项、默认地址及路径都会使用该声明。目录是代码中的只读声明，运行时的密钥、模型名和实际地址仍由管理员配置。

接入不同的聊天协议时，在 `app/providers/` 新建 `ChatProtocol` 子类，按需覆盖以下方法，再把实例填入 `ProviderSpec` 的 `protocol` 参数。可参考 [Responses](../app/providers/responses.py)、[Gemini](../app/providers/gemini.py) 和 [测试中的最小协议](../tests/test_service_architecture.py)。

| 方法或属性 | 作用 |
| --- | --- |
| `encode` / `decode` | 在内部 Chat 消息和服务商请求、响应之间转换 |
| `event` | 读取单个流事件，产生 `StreamPart` 或跳过无正文事件，工具分片交给本轮的 `ToolCallStream` |
| `models` / `count_request` | 解析模型目录和原生计数请求。默认 Chat 转 Responses 计数会标为估算 |
| `authorize` / `stream_url` | 构造请求头和流式地址 |
| `native_fields` | 保存下一轮工具调用所需的协议特有消息字段 |

适配器在请求间复用，请保持无状态。协议特有的推理参数和预算字段若超出现有约定，还要检查 `inference.py` 与 `transport.py`。生图或其他原生接口单独适配。

## 新增任务和插件工具

- 增加路由任务时将任务名加入 `routing.TASKS`，调用方用 `task_type` 指定。面板根据后台返回的清单生成路由项，可在 `web/providers.js` 的 `taskLabels` 中提供中文名称。
- 增加模型能力时在 `routing.FEATURES` 登记，实现探测请求、结果判定和相应的候选排序规则。面板标签使用 `featureLabels`。
- 插件已有工具可随请求传入 `tools` 和 `tool_handler`。跨请求共用时调用 `register_plugin_tools`，并在卸载时调用 `unregister_plugin_tools`。保持注册名与 `consumer_plugin` 一致。
- 为中央服务新增一种工具来源时，构造 `ToolGroup(definitions, handler)` 并在会话编排中确定优先级。由 `RequestTools` 执行超时控制、审计和进度通知。

## 离线验证

安装项目和模块依赖，把 ElainaBot_v2 框架根目录加入 `PYTHONPATH` 后，在模块仓库根目录执行。

```shell
python -B -m unittest discover -s ai_llm/tests -v
python -B -m unittest discover -s ai_dev/tests -v
```

测试使用临时数据、回环 HTTP 和模拟工具，不需要真实模型密钥。发布时应包含完整的 `app/chat/`、`app/providers/`、`app/native_features/` 和各插件新增的服务文件。
