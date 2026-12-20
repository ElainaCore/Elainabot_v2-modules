"""内置任务指南。确定的只读查询直接用本轮采样回答，复合请求交给模型。"""

import re

# 匹配整个请求，避免把“检查状态并修复…”截成简单查询。
_PREFIX = r"(?:请)?(?:帮我|给我|麻烦)?(?:检查|查看|查询|看看|检测|显示|获取|列出|列举)?(?:一下|下)?(?:当前|现在)?(?:的)?"
_STATUS = re.compile(
    _PREFIX + r"(?:系统(?:与|和|及|、|跟|以及)?框架|框架(?:与|和|及|、|跟|以及)?系统|系统|框架)"
    r"(?:的)?(?:运行状态|运行情况|健康状态|健康情况|状态|资源占用|是否正常|运行是否正常)"
    r"(?:(?:和|与|及|、)(?:资源占用|内存占用|CPU占用))?(?:如何|怎么样|吗)?",
    re.IGNORECASE,
)
_PLUGINS = re.compile(
    _PREFIX + r"(?:全部|所有|已安装)?(?:的)?插件(?:列表|清单|有哪些|都有哪些|名称|名字)?"
)


def direct_query(text: str) -> str:
    query = re.sub(r"\s+", "", text).strip("。！？?!，,~～")
    if _STATUS.fullmatch(query):
        return "system_info"
    if _PLUGINS.fullmatch(query) and any(
        word in query
        for word in ("所有", "全部", "列表", "清单", "有哪些", "名称", "名字", "列出", "列举")
    ):
        return "list_plugins"
    return ""


def render_snapshot(name: str, result: dict) -> str:
    if name == "list_plugins":
        items = result["plugins"]
        labels = []
        for item in items:
            status = (
                "加载异常" if item.get("error") else "已启用" if item.get("enabled") else "未启用"
            )
            labels.append(f"- {item['name']}（{status}，{item['handler_count']} 个处理器）")
        return "\n".join([f"框架登记了 {len(items)} 个插件。", *labels])

    lines = [f"**系统**　{result['os']}，Python {result['python']}"]
    if "cpu_percent" in result:
        lines.append(f"- CPU 使用率 {result['cpu_percent']}%")
    if mem := result.get("memory"):
        lines.append(f"- 内存使用率 {mem['percent']}%（{mem['used_mb']} / {mem['total_mb']} MiB）")
    if proc := result.get("process"):
        lines.append(f"- 框架进程占用 {proc['memory_mb']} MiB，{proc['threads']} 个线程")
    if "psutil_error" in result:
        lines.append("- 部分资源指标未能采集。")
    if fw := result.get("framework"):
        lines.append(f"\n**框架**　{fw['plugins']} 个插件，{fw['handlers']} 个命令处理器")
        if "bots" in fw:
            lines.append(f"- 已注册 {fw['bots']} 个机器人，未逐个检查连接。")
        if "modules" in fw:
            lines.append(f"- 已启用 {fw['modules']} 个模块。")
        if "plugin_errors" in fw:
            errors = fw["plugin_errors"]
            lines.append(
                "- 加载异常的插件有 " + "、".join(errors) if errors else "- 未记录插件加载错误。"
            )
    else:
        lines.append("\n插件管理器不可用，未能读取框架状态。")
    return "\n".join(lines)


# 兼容有、无插件能力注册接口的中央服务。按当前目标直接注入一份简短指南。
GUIDES = {
    "elaina-framework-health": (
        "框架运行状态",
        "查询系统资源、机器人数量和插件加载状态。",
        "优先用 system_info。仅在需要具体插件名、错误或启用状态时补 list_plugins。"
        "已有采样直接报告，区分注册数与在线数、瞬时值与趋势。状态查询无需读取源码、运行测试或修改配置。",
    ),
    "elaina-plugin-development": (
        "Elaina 插件开发规范",
        "创建或修改插件，验证命令与热重载。",
        "新建时优先读 docs/AI.md 的相关部分，按需补读 docs/plugins/ 下的专题。"
        "从 core.plugin.decorators 导入 handler，用 async def fn(event, match) 和 await event.reply 回复。"
        "使用 plugins/<目录>/main.py 作为新插件入口，子模块用相对导入。仅在文档不足时查相关实现。"
        "修改已有插件时直接检查目标和受影响的调用点。拿到必要依据即动手，保留已有改动。",
    ),
    "elaina-debugging": (
        "Elaina 故障诊断",
        "定位加载失败、命令未匹配、配置错误或接口异常。",
        "围绕首个失败环节检查。加载问题看 list_plugins 的 error，匹配问题看 list_handlers 的 pattern 和权限。"
        "只在需要追踪实现时搜索目标目录。区分已证实原因和推测。仅排查时给出结论和缺失证据即可。",
    ),
    "elaina-code-review": (
        "Elaina 代码审查",
        "审查改动、回归、权限和资源清理。",
        "先看相关差异或指定范围，再按需查调用方。按严重程度列出可复现问题、文件位置及影响。"
        "没有发现问题时说明检查范围和未覆盖风险。单纯审查不改文件。",
    ),
}


def guide_for(text: str) -> str:
    if any(word in text for word in ("审查", "审阅", "评审", "review")):
        return "elaina-code-review"
    if any(
        word in text
        for word in ("排查", "故障", "报错", "异常", "失效", "不响应", "失败", "调试", "修复")
    ):
        return "elaina-debugging"
    if "插件" in text and any(
        word in text
        for word in ("写", "创建", "新建", "新增", "开发", "做", "实现", "修改", "优化", "重构")
    ):
        return "elaina-plugin-development"
    if any(
        word in text
        for word in ("系统状态", "框架状态", "内存占用", "资源占用", "运行情况", "cpu占用")
    ):
        return "elaina-framework-health"
    return ""
