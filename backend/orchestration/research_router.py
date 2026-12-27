"""研究技能路由（2026-12-04，智能体能力优化 M9）。

按查询类型把侦察请求路由到合适的调研后端，避免"一刀切"用 scout_deep 处理
所有请求（文献类用 deep 管线、代码类用代码检索、通用问题用 web 搜索）。

三种后端：

- ``academic``：文献调研管线 —— ``scout_deep.research()``（WikiResearch 深度
  调研，产出结构化 ``ResearchReport``）。
- ``code``：代码侦察 —— 只读 scout agent，代码焦点 system prompt，优先使用
  GlobSearch/GrepSearch/codebase_search。
- ``web``：通用 web 侦察 —— 只读 scout agent，web 焦点 system prompt，使用
  web_search/web_fetch。

路由失败（classifier 抛异常 / 未知后端）一律降级为默认 ``web``（不阻断侦察）。

进度流约定：分类完成后向 producer emit 一条 ``kind="tool_call"`` 事件，
``text="研究后端: <label>"``，前端据此显示当前走的后端（与现有 scout 进度条
无缝衔接）。
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Literal, Optional

ResearchBackend = Literal["academic", "code", "web"]

logger = logging.getLogger(__name__)

#: 文献/学术关键词（任一命中 → academic）。
_ACADEMIC_RE = re.compile(
    r"(?:论文|文献|引用|研究综述|文献综述|bibliography|reference(?:s)?|arxiv|scholar|doi"
    r"|\bcite(?:d|s)?\b|\bcitation(?:s)?\b)",
    re.IGNORECASE,
)

#: 代码关键词（必须同时匹配标识符才判 code，避免"实现一下"这类日常说法误触发）。
_CODE_KEYWORD_RE = re.compile(
    r"(?:实现|重构|debug|报错|bug|fix|\bapi\b|\bimplement|\brefactor|\berror\b)",
    re.IGNORECASE,
)

#: 代码标识符（任一命中即视为"含代码标识符"，与 code 关键词 AND 组合）：
#:
#: 1. 反引号包裹的标识符 / 函数调用：``parse_config`` / ``login_handler()``
#: 2. 全小写 dotted 路径：``os.path`` / ``backend.auth.login``（至少两段，每段 ≥2 字符）
#: 3. PascalCase dotted：``Module.func`` / ``ChatDispatcher.dispatch()``
#: 4. 函数调用形态：``parse_config()`` / ``login_handler()``（3+ 字符 + 括号）
_CODE_IDENTIFIER_RE = re.compile(
    r"`[A-Za-z_][A-Za-z0-9_]*`"  # 反引号标识符
    r"|`[A-Za-z_][A-Za-z0-9_]*\(\)`"  # 反引号函数调用
    r"|\b[a-z_][a-z0-9_]{1,}(?:\.[a-zA-Z_][a-zA-Z0-9_]{1,})+"  # 全小写 dotted
    r"|\b[A-Z][A-Za-z0-9_]+(?:\.[A-Za-z_][A-Za-z0-9_]{1,})+"  # PascalCase dotted
    r"|\b[a-zA-Z_][a-zA-Z0-9_]{2,}\(\)"  # 函数调用（3+ 字符 + 括号）
)

#: 本地路径判据（2026-12-27，会话 0129a189 复盘）：消息点名本机路径
#: （POSIX ``/a/b``、``~/a``、Windows ``C:\a``）即本地代码/文件任务 → code。
#: 「分析这个项目 /home/fz/project/sage」这类纯路径+中文请求无代码关键词，
#: 旧逻辑会落到默认 web（实测跑了网络检索）。URL 的 ``://`` 不命中；冒号
#: 分隔符要求前一位非字母数字（review L2）→ ``file:/tmp`` / ``s3:/bucket``
#: 等 URI scheme 不误判。
_LOCAL_PATH_RE = re.compile(
    r"(?:^|[\s\"'（(：]|(?<![A-Za-z0-9]):)"
    r"(?:~?/[A-Za-z0-9_.\-]+|[A-Za-z]:[\\/][^\s\"'）)]+)"
)

#: 后端的人类可读标签（进度流事件文案）。
_BACKEND_LABELS: Dict[ResearchBackend, str] = {
    "academic": "文献调研管线",
    "code": "代码侦察",
    "web": "通用 web 检索",
}

#: 后端专属 system prompt —— 仅用于 code / web 的只读 scout agent。
#: academic 走 ``scout_deep.research()`` 不用 scout system prompt。
_CODE_SCOUT_SYSTEM_PROMPT = (
    "你是代码侦察员。用只读工具快速定位相关代码：搜索函数/类/模块定义，"
    "grep 关键词，读相关文件。纪律：只读不写；少量几轮工具调用即可；"
    "最后输出分点事实清单（每条一句话并注明文件位置），不做代码修改，"
    "不提方案建议。"
)

_WEB_SCOUT_SYSTEM_PROMPT = (
    "你是网络侦察员。用 web_search/web_fetch 工具快速收集公开网络信息。"
    "纪律：只读不写；少量几轮工具调用即可；最后输出分点事实清单（每条"
    "一句话并注明来源 URL），不做方案建议，不写任何文件。"
)

#: P1-4（2026-12-10）：lite scout 的统一结构化输出模板（追加到任何 scout
#: system prompt 之后）。解析器 ``scout_facts.parse_structured_scout`` 识别
#: 这四个小节 + 2026-12-18 新增负证据小节「未检查」（UNKNOWN_NOT_CHECKED，
#: 单独收集为 unchecked，不混入 facts/sections）；LLM 未按结构输出时回退
#: 既有 bullet 解析。
SCOUT_STRUCTURED_OUTPUT_TEMPLATE = (
    "\n\n最后按以下 Markdown 小标题输出侦察结果（没有内容的节可省略）：\n"
    "## 相关文件\n"
    "- 路径:行号 — 一句话说明\n"
    "## 关键事实\n"
    "- 事实正文（来源：文件路径或 URL）\n"
    "## 架构与结构\n"
    "- 结构/分层/关键模块的事实\n"
    "## 建议起点\n"
    "- 最值得先查看的文件/函数（仅指引，不是方案建议）\n"
    "## 未检查\n"
    "- 未能核实或未覆盖的范围（确认无法检查时才写，不要猜测）\n"
    "关键事实不超过 10 条；不做方案建议，不写任何文件。"
)


def should_escalate_to_deep(
    backend: ResearchBackend, complexity: Optional[str], facts: Any
) -> bool:
    """lite 侦察零事实时是否升级 deep（P1-4，纯函数便于测试）。

    仅 ``web`` 后端 + ``complex`` 复杂度的任务升级；``code`` 后端没有代码
    图谱级 deep 管线，academic 本就 deep 优先，均不升级。
    """
    if backend != "web":
        return False
    if (complexity or "").strip().lower() != "complex":
        return False
    if isinstance(facts, str):
        return not facts.strip()
    if isinstance(facts, (list, tuple, dict, set)):  # noqa: UP038 - Py3.8 LTS
        return len(facts) == 0
    return not facts


def classify_research_backend(message: str) -> ResearchBackend:
    """按关键词/标识符/本地路径路由。失败一律回落 ``web``。

    优先级：academic > code > web。academic 关键词覆盖面窄且明确，优先判定；
    code 需要"关键词 + 标识符"同时命中（避免"实现一下"这类日常表述误触发），
    或消息点名本地路径（POSIX ``/…`` / ``~/…`` / Windows ``C:\\…``）——
    本地仓库/文件分析请求（如「分析这个项目 /path/to/repo」）不走 web；
    其余一律 web。
    """
    if not message or not message.strip():
        return "web"
    try:
        if _ACADEMIC_RE.search(message):
            return "academic"
        if (
            _CODE_KEYWORD_RE.search(message) and _CODE_IDENTIFIER_RE.search(message)
        ) or _LOCAL_PATH_RE.search(message):
            return "code"
        return "web"
    except Exception:  # noqa: BLE001 —— 分类器自身崩溃必须降级，不阻断
        logger.warning("研究后端分类异常，降级为 web", exc_info=True)
        return "web"


def research_backend_label(backend: ResearchBackend) -> str:
    """后端的人类可读标签（进度流事件 ``text`` 字段）。"""
    return _BACKEND_LABELS.get(backend, _BACKEND_LABELS["web"])


def research_backend_system_prompt(backend: ResearchBackend) -> Optional[str]:
    """后端专属 system prompt；academic 返回 None（走 scout_deep，不用 scout prompt）。"""
    if backend == "code":
        return _CODE_SCOUT_SYSTEM_PROMPT
    if backend == "web":
        return _WEB_SCOUT_SYSTEM_PROMPT
    return None


def research_routing_report(
    backend: ResearchBackend,
    *,
    success: bool = True,
    reason: Optional[str] = None,
) -> Dict[str, Any]:
    """生成 ``scout_facts_detail["research_report"]`` 的路由结果载荷。

    字段约定：

    - ``backend`` —— 选定的后端（``academic``/``code``/``web``）。
    - ``label`` —— 人类可读标签（与进度流文案一致）。
    - ``success`` —— 路由 + 后端执行是否成功；失败时调用方已降级到 web。
    - ``reason`` —— 分类依据（可选；用于调试与前端 tooltip 显示）。
    """
    payload: Dict[str, Any] = {
        "backend": backend,
        "label": research_backend_label(backend),
        "success": success,
    }
    if reason:
        payload["reason"] = reason
    return payload


__all__ = [
    "ResearchBackend",
    "SCOUT_STRUCTURED_OUTPUT_TEMPLATE",
    "classify_research_backend",
    "research_backend_label",
    "research_backend_system_prompt",
    "research_routing_report",
    "should_escalate_to_deep",
]
