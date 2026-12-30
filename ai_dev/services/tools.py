"""内置 Agent 的工具目录及兼容调用入口。"""

import asyncio

from . import tool_handlers as handlers
from .tool_catalog import Tool, ToolCatalog
from .tool_handlers import ROOT as ROOT


async def _t_batch_read(calls: list) -> dict:
    """并发执行有限数量的只读查询；不允许嵌套或执行写入工具。"""
    if not isinstance(calls, list) or not 1 <= len(calls) <= 8:
        raise ValueError("calls 必须包含 1 到 8 个查询")
    allowed = catalog.batch_names()
    for call in calls:
        if not isinstance(call, dict) or call.get("name") not in allowed:
            raise ValueError("batch_read 只接受只读工具")
        if not isinstance(call.get("arguments", {}), dict):
            raise ValueError("arguments 必须是对象")

    async def query(call):
        try:
            result = await run_tool(call["name"], call.get("arguments", {}))
            return {"name": call["name"], "result": result}
        except Exception as error:
            return {"name": call["name"], "error": str(error)}

    return {"results": await asyncio.gather(*(query(call) for call in calls))}


catalog = ToolCatalog(
    [
        Tool(
            "search_code",
            handlers._t_search_code,
            "在仓库内的目录或单个文件中按文本搜索代码，返回文件、行号和匹配内容；也接受 list_plugins 返回的插件 name。",
            {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "path": {
                        "type": "string",
                        "description": "相对仓库根的目录或文件路径，默认 '.'",
                    },
                    "pattern": {
                        "type": "string",
                        "description": "文件 glob，例如 *.py",
                    },
                    "case_sensitive": {"type": "boolean"},
                    "limit": {"type": "integer"},
                },
                "required": ["query"],
            },
            modes=("analyze", "reader", "review"),
            reusable=True,
        ),
        Tool(
            "check_python",
            handlers._t_check_python,
            "使用 Python AST 对仓库内指定 Python 文件执行无副作用语法检查。",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            modes=("analyze", "review"),
            reusable=True,
            verification=True,
            success_key="ok",
        ),
        Tool(
            "list_dir",
            handlers._t_list_dir,
            "列出仓库内某个目录下的文件与子目录；也接受 list_plugins 返回的插件 name。",
            {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "相对仓库根的路径, 默认 '.'",
                    }
                },
            },
            modes=("analyze", "reader"),
            reusable=True,
        ),
        Tool(
            "read_file",
            handlers._t_read_file,
            "读取仓库内任意正常文本文件的内容与 SHA-256 版本哈希；新建插件时优先读取 docs/AI.md 和 docs/plugins/README.md，其他文件仍可按任务需要读取。",
            {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "相对仓库根的文件路径"}},
                "required": ["path"],
            },
            modes=("analyze", "reader", "review"),
            reusable=True,
        ),
        Tool(
            "read_ranges",
            handlers._t_read_ranges,
            "按行号批量读取一个或多个文件的局部范围；定位完成后用它代替整文件读取。",
            {
                "type": "object",
                "properties": {
                    "ranges": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 20,
                        "items": {
                            "type": "object",
                            "properties": {
                                "path": {"type": "string"},
                                "start": {"type": "integer"},
                                "end": {"type": "integer"},
                            },
                            "required": ["path", "start", "end"],
                        },
                    },
                    "max_chars": {"type": "integer"},
                },
                "required": ["ranges"],
            },
            modes=("analyze", "reader", "review"),
            reusable=True,
        ),
        Tool(
            "code_outline",
            handlers._t_code_outline,
            "读取单个源码文件的导入、类、函数、装饰器和插件元数据轮廓，不回传整份源码。",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            modes=("analyze", "reader", "review"),
            reusable=True,
        ),
        Tool(
            "inspect_plugin",
            handlers._t_inspect_plugin,
            "一次识别插件目录的文件、入口、测试、配置与主要符号轮廓；path 可直接使用 list_plugins 返回的 path 或 name。",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            modes=("analyze", "reader"),
            reusable=True,
        ),
        Tool(
            "find_references",
            handlers._t_find_references,
            "在指定目录或单个文件中查找符号的定义和引用位置；也接受 list_plugins 返回的插件 name。",
            {
                "type": "object",
                "properties": {
                    "symbol": {"type": "string"},
                    "path": {
                        "type": "string",
                        "description": "相对仓库根的目录或文件路径，默认 '.'",
                    },
                    "pattern": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["symbol"],
            },
            modes=("analyze", "reader", "review"),
            reusable=True,
        ),
        Tool(
            "write_file",
            handlers._t_write_file,
            "写入/创建仓库内的文件 (会覆盖整个文件并自动创建父目录)。用于新建文件或整体重写; 若只改大文件的一小部分请优先用 edit_file。",
            {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": "相对仓库根的文件路径, 如 plugins/demo/main.py",
                    },
                    "content": {"type": "string", "description": "完整文件内容"},
                },
                "required": ["path", "content"],
            },
            change="path",
        ),
        Tool(
            "edit_file",
            handlers._t_edit_file,
            "对已存在文件做局部精确替换 (不重写整文件), 修改大插件时优先用它以省 token 并避免误改。 "
            "old_string 必须与文件内容逐字符精确匹配 (含缩进/换行), 并需在文件中唯一 "
            "(建议带上目标行前后若干行作为锚点); 不唯一会报错, 需补充上下文或传 replace_all=true。",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对仓库根的文件路径"},
                    "old_string": {
                        "type": "string",
                        "description": "要被替换的原文片段 (逐字符精确, 含缩进/换行, 需唯一)",
                    },
                    "new_string": {
                        "type": "string",
                        "description": "替换后的新内容 (留空表示删除该片段)",
                    },
                    "replace_all": {
                        "type": "boolean",
                        "description": "是否替换全部出现处 (如重命名变量), 默认 false 只替换唯一的一处",
                    },
                    "expected_sha256": {
                        "type": "string",
                        "description": "可选；read_file 返回的 SHA-256。文件已变化时拒绝写入。",
                    },
                },
                "required": ["path", "old_string"],
            },
            change="path",
        ),
        Tool(
            "delete_file",
            handlers._t_delete_file,
            "删除仓库内的文件或目录。",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
            change="path",
            success_key="deleted",
        ),
        Tool(
            "list_plugins",
            handlers._t_list_plugins,
            "列出所有插件及其规范仓库 path、加载状态、handler 数、是否大型插件和报错信息；后续文件工具优先使用返回的 path。",
            {"type": "object", "properties": {}},
            modes=("analyze", "reader"),
        ),
        Tool(
            "list_handlers",
            handlers._t_list_handlers,
            "列出当前所有已注册的命令处理器 (名称/正则/描述/所属插件)。",
            {"type": "object", "properties": {}},
            modes=("analyze",),
        ),
        Tool(
            "reload_plugin",
            handlers._t_reload_plugin,
            "热重载指定插件目录并返回自检结果 (handler 数与报错)。编写或修改插件后用它测试是否能正常加载。",
            {
                "type": "object",
                "properties": {"name": {"type": "string", "description": "插件目录名, 如 alone"}},
                "required": ["name"],
            },
            verification=True,
            success_key="loaded",
        ),
        Tool(
            "test_command",
            handlers._t_test_command,
            "主动模拟用户发送一条指令并真实触发匹配的处理器, 验证功能是否正常 "
            "(网络请求/定时器等会真实运行)。编写或修改插件并 reload_plugin 自检通过后, "
            "应再用本工具实际跑一遍指令。仅 success=true 才表示测试通过；"
            "matched=false、timed_out=true 或 error 非空都表示失败。",
            {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": '要测试的指令文本, 如 "ping" 或 "天气 北京"',
                    },
                    "user_id": {
                        "type": "string",
                        "description": "模拟的发送者 ID, 默认 10000001",
                    },
                    "group_id": {
                        "type": "string",
                        "description": "群号; 提供则模拟群聊, 不提供则模拟私聊(C2C)",
                    },
                    "as_owner": {
                        "type": "boolean",
                        "description": "是否以主人身份触发 (可测试 owner_only 指令), 默认 true",
                    },
                    "timeout": {
                        "type": "integer",
                        "description": "处理器执行超时秒数, 默认 15, 上限 120",
                    },
                },
                "required": ["text"],
            },
            verification=True,
            success_key="matched",
            failure_key="timed_out",
        ),
        Tool(
            "get_config",
            handlers._t_get_config,
            "读取框架配置 (settings 或 bot), api_key 会被隐去。",
            {
                "type": "object",
                "properties": {"file": {"type": "string", "enum": list(handlers._CONFIG_FILES)}},
            },
            modes=("analyze",),
        ),
        Tool(
            "set_config",
            handlers._t_set_config,
            "修改框架配置项并保存 (热加载生效)。key 为点号路径。",
            {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "enum": list(handlers._CONFIG_FILES)},
                    "key": {"type": "string", "description": "如 web.framework_name"},
                    "value": {"description": "要设置的值 (字符串/数字/布尔/列表/对象)"},
                },
                "required": ["file", "key", "value"],
            },
            change="config",
            success_key="saved",
        ),
        Tool(
            "system_info",
            handlers._t_system_info,
            "一次读取 OS、Python、CPU、内存、进程、机器人、模块、插件加载错误及处理器数量。",
            {"type": "object", "properties": {}},
            modes=("analyze",),
        ),
        Tool(
            "git_status",
            handlers._t_git_status,
            "读取当前框架工作区的 Git 未提交文件列表。",
            {"type": "object", "properties": {}},
            modes=("analyze", "review"),
        ),
        Tool(
            "git_diff",
            handlers._t_git_diff,
            "读取当前工作区的 Git diff；可选 path 限定到仓库内文件。",
            {
                "type": "object",
                "properties": {"path": {"type": "string"}},
            },
            modes=("analyze", "review"),
        ),
        Tool(
            "send_qq_message",
            handlers._t_send_qq_message,
            "通过框架已连接的机器人主动发送一条 QQ 消息。",
            {
                "type": "object",
                "properties": {
                    "target_type": {"type": "string", "enum": ["group", "private"]},
                    "target_id": {"type": "string", "description": "群号或 QQ 号"},
                    "text": {"type": "string"},
                    "appid": {"type": "string", "description": "多机器人时指定 appid"},
                },
                "required": ["target_type", "target_id", "text"],
            },
            success_key="sent",
        ),
        Tool(
            "run_tests",
            handlers._t_run_tests,
            "仅运行已有 python -m pytest 或 python -m unittest 测试套件，不接受 shell 命令。状态查询、读文件、搜索代码请用对应专用工具。",
            {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "path": {"type": "string"},
                    "timeout": {"type": "integer"},
                },
            },
            reusable=True,
            verification=True,
        ),
        Tool(
            "verify_change",
            handlers._t_verify_change,
            "按语法检查、已有测试、热重载、真实命令的固定顺序验证改动，并返回差异证据。",
            {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 40,
                        "items": {"type": "string"},
                    },
                    "plugin": {"type": "string"},
                    "command_text": {"type": "string"},
                    "test_suite_command": {"type": "string"},
                    "test_path": {"type": "string"},
                    "timeout": {"type": "integer"},
                },
                "required": ["paths"],
            },
            reusable=True,
            verification=True,
            success_key="success",
        ),
        Tool(
            "update_plan",
            None,
            "创建或更新当前任务计划；复杂开发在读取后列出步骤，实施和验证时更新状态。",
            {
                "type": "object",
                "properties": {
                    "explanation": {"type": "string"},
                    "steps": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 12,
                        "items": {
                            "type": "object",
                            "properties": {
                                "step": {"type": "string"},
                                "status": {
                                    "type": "string",
                                    "enum": ["pending", "in_progress", "completed"],
                                },
                            },
                            "required": ["step", "status"],
                        },
                    },
                },
                "required": ["steps"],
            },
            modes=("analyze",),
        ),
        Tool(
            "batch_read",
            _t_batch_read,
            "并发执行 1 到 8 个独立只读查询。禁止写入、重载、测试和嵌套调用。",
            {
                "type": "object",
                "properties": {
                    "calls": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 8,
                        "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "arguments": {"type": "object"},
                            },
                            "required": ["name"],
                        },
                    }
                },
                "required": ["calls"],
            },
            modes=("analyze",),
        ),
    ]
)
TOOLS_SCHEMA = catalog.schemas
_DISPATCH = catalog.handlers


def schemas_for_mode(mode: str) -> list[dict]:
    """按 Agent 职责返回工具集；开发执行模式直接提供全部工具。"""
    return catalog.for_mode(mode)


async def run_tool(name: str, args: dict) -> dict:
    """执行工具, 返回结果 dict; 异常由调用方捕获"""
    func = _DISPATCH.get(name)
    if not func:
        raise ValueError(f"未知工具: {name}")
    args = args or {}
    return await func(**args)
