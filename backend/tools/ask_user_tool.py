"""ask_user_question 工具 —— agent 向用户提问（M2 part B）。

设计（与 claw-code AskUserQuestion 对齐）:

- **本模块是纯渲染器**: ``execute()`` 只把（由 agent 循环注入的）用户应答
  渲染成 ToolResult，不与闸口交互。闸口交互（发事件、await 应答、超时
  兜底）全部由 ``backend.core.legacy.agent.run_loop`` 负责——和 M1 审批流
  "循环拥有 gate" 的职责划分一致。
- run_loop 在分发前特判工具名 ``ask_user_question``：先
  ``validate_ask_user_args()`` 校验参数（question 非空、options 数量在配置的
  上下限内且每项有 label），再发 ASK_USER_QUESTION 事件、await UserQuestionGate，
  最后以 ``answers`` / ``custom`` 注入的方式调用本工具。
- 超时未应答 → 循环注入空应答，本工具渲染"用户未回答"软结果；agent
  带着该结果继续跑（永不挂起）。

能力分级见 ``backend.tools.permissions.TOOL_CAPABILITIES``：READ（零副作用）。
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from .base import BaseTool, ToolResult, ToolSchema

logger = logging.getLogger(__name__)

#: 工具名常量（run_loop 特判 / 测试共用）
ASK_USER_QUESTION_TOOL_NAME = "ask_user_question"

#: fail-safe 默认值 —— 设置读取失败时回落（运行时值与 schema 均由
#: ``_load_ask_user_limits()`` 动态提供，见 OrchSettings）。
MIN_OPTIONS = 2
MAX_OPTIONS = 4

#: 未应答时的软结果文案（agent 据此自行选择合理默认值）
UNANSWERED_RESULT_TEXT = "用户未回答，请自行决定合理默认值"

#: P2-X（2026-12-17）：定时提问（timed ask）常量 —— 到达 timeout_secs 仍未
#: 回答时先返回 pending 软结果让 agent 继续；答案稍后仍可补答送达。
DEFAULT_TIMED_ASK_TIMEOUT_S = 120
MIN_TIMED_ASK_TIMEOUT_S = 5
MAX_TIMED_ASK_TIMEOUT_S = 600
TIMED_OUT_RESULT_TEXT = (
    "用户暂未回答（已转入后台等待）。请继续推进不依赖该问题的工作；"
    "若用户稍后回答，答案将作为补充消息送达。"
)
#: 迟到回答正文总字符上限（超出截断 —— 防账本/后续上下文预算膨胀）。
MAX_LATE_ANSWER_CHARS = 4000


def _load_ask_user_limits() -> Dict[str, int]:
    """从 OrchSettings 加载 ask_user_question 的动态限制。

    Fail-safe：任一读取失败回落硬编码默认值，绝不抛穿。返回 dict 方便
    _validate_options 直接索引（避免重复读取）。

    Returns:
        Dict with keys: min_options_per_question, max_options_per_question
    """
    try:
        from backend.orchestration.orch_settings import load_orch_settings

        orch = load_orch_settings()
        return {
            "min_options_per_question": orch.min_options_per_question,
            "max_options_per_question": orch.max_options_per_question,
        }
    except Exception:  # noqa: BLE001 — 读配置失败回落硬编码默认
        logger.debug("ask_user_question 限制读取失败，回落默认值", exc_info=True)
        return {
            "min_options_per_question": MIN_OPTIONS,
            "max_options_per_question": MAX_OPTIONS,
        }


def _validate_options(options: Any) -> Optional[str]:  # noqa: PLR0911 — 级联校验早退可读性优先
    """校验 options 列表（动态限制，每项含非空唯一 label）；合法返回 None。"""
    if not isinstance(options, list):
        return "options 必须是列表"

    # 动态加载限制
    limits = _load_ask_user_limits()
    min_opts = limits["min_options_per_question"]
    max_opts = limits["max_options_per_question"]

    if not min_opts <= len(options) <= max_opts:
        return f"options 数量必须在 {min_opts}-{max_opts} 之间，实际 {len(options)}"
    seen_labels = set()
    for idx, opt in enumerate(options):
        if not isinstance(opt, dict):
            return f"options[{idx}] 必须是对象"
        label = opt.get("label")
        if not isinstance(label, str) or not label.strip():
            return f"options[{idx}].label 必须是非空字符串"
        if label in seen_labels:
            return f"options[{idx}].label 与前面选项重复: {label}"
        seen_labels.add(label)
        description = opt.get("description")
        if description is not None and not isinstance(description, str):
            # 审查加固: 非字符串 description 会穿透到 React 渲染层炸 UI
            return f"options[{idx}].description 必须是字符串（可选）"
    return None


def validate_ask_user_args(  # noqa: PLR0911 — 级联校验早退可读性优先
    args: Dict[str, Any],
) -> Optional[str]:
    """校验 LLM 传入的 ask_user_question 参数；合法返回 None，否则返回错误描述。

    约束（镜像 Claude AskUserQuestion）:
    - ``question``: 非空字符串
    - ``header``:   可选字符串
    - ``options``:  数量在 ``minOptionsPerQuestion``–``maxOptionsPerQuestion``
                    范围内的列表，每项是含非空 ``label`` 的对象，
                    可选 ``description``
    - ``multi_select``: 可选布尔
    """
    question = args.get("question")
    if not isinstance(question, str) or not question.strip():
        return "question 必须是非空字符串"

    header = args.get("header")
    if header is not None and not isinstance(header, str):
        return "header 必须是字符串（可选）"

    options_error = _validate_options(args.get("options"))
    if options_error is not None:
        return options_error

    multi_select = args.get("multi_select")
    if multi_select is not None and not isinstance(multi_select, bool):
        return "multi_select 必须是布尔值（可选）"

    # P2-X：定时提问参数（可选；不传 = 旧阻塞语义）。
    timed = args.get("timed")
    if timed is not None and not isinstance(timed, bool):
        return "timed 必须是布尔值（可选）"
    timeout_secs = args.get("timeout_secs")
    if timeout_secs is not None:
        if isinstance(timeout_secs, bool) or not isinstance(timeout_secs, int):
            return "timeout_secs 必须是整数（可选）"
        if not (
            MIN_TIMED_ASK_TIMEOUT_S
            <= timeout_secs
            <= MAX_TIMED_ASK_TIMEOUT_S
        ):
            return (
                f"timeout_secs 必须在 {MIN_TIMED_ASK_TIMEOUT_S}-"
                f"{MAX_TIMED_ASK_TIMEOUT_S} 之间"
            )

    return None


def resolve_timed_timeout(args: Dict[str, Any]) -> Optional[int]:
    """解析定时提问等待秒数；非 timed 返回 None（旧阻塞语义）。

    ``timed=True`` 时取 ``timeout_secs``（缺省/非法回落默认 120）。
    """
    if args.get("timed") is not True:
        return None
    raw = args.get("timeout_secs")
    if (
        isinstance(raw, int)
        and not isinstance(raw, bool)
        and MIN_TIMED_ASK_TIMEOUT_S <= raw <= MAX_TIMED_ASK_TIMEOUT_S
    ):
        return raw
    return DEFAULT_TIMED_ASK_TIMEOUT_S


def format_late_answer_message(
    request_id: str,
    question: str,
    answers: Sequence[str],
    custom: Optional[str],
) -> str:
    """迟到回答注入文本（P2-X）：选项/补充文本；空答返回空串（不生成消息）。"""
    selected = [str(a) for a in answers if str(a).strip()]
    custom_text = custom.strip() if isinstance(custom, str) else ""
    if not selected and not custom_text:
        return ""
    parts: List[str] = []
    if selected:
        parts.append("选项：" + "、".join(selected))
    if custom_text:
        parts.append(f"补充：{custom_text}")
    text = (
        f"【用户迟到回答 · 问题 {request_id}】问题：{question}\n"
        + "回答：" + "；".join(parts)
    )
    if len(text) > MAX_LATE_ANSWER_CHARS:
        marker = "…（已截断）"
        text = text[: MAX_LATE_ANSWER_CHARS - len(marker)] + marker
    return text


def render_answer_result(
    answers: Sequence[str],
    custom: Optional[str],
    *,
    timed_out: bool = False,
) -> ToolResult:
    """把用户应答渲染为 ToolResult（纯函数，供 execute 复用）。

    - ``timed_out=True``（P2-X 定时提问到期未答）→ 成功结果 +
      ``TIMED_OUT_RESULT_TEXT`` pending 软提示（agent 继续，迟到回答后续送达）。
    - 有选项 / 有自由文本 → 成功结果，content 为渲染后的应答文本。
    - 两者皆空（超时 / 用户 Escape 空提交）→ 成功结果 +
      ``UNANSWERED_RESULT_TEXT`` 软提示（工具本身未失败，is_error=False）。
    """
    if timed_out:
        return ToolResult(success=True, content=TIMED_OUT_RESULT_TEXT)
    selected = [str(a) for a in answers if str(a).strip()]
    custom_text = custom.strip() if isinstance(custom, str) else ""

    if not selected and not custom_text:
        return ToolResult(success=True, content=UNANSWERED_RESULT_TEXT)

    lines: List[str] = ["用户已回答:"]
    lines.extend(f"- {item}" for item in selected)
    if custom_text:
        lines.append(f"补充说明: {custom_text}")
    return ToolResult(success=True, content="\n".join(lines))


class AskUserQuestionTool(BaseTool):
    """ask_user_question —— 把用户应答渲染为工具结果（纯渲染器）。"""

    def _build_schema(self) -> ToolSchema:
        # 动态读取当前配置的选项数上下限 —— schema 与运行期校验保持一致，
        # 避免「schema 写 2-4、运行期要求 3-6」这种会让 LLM 反复被拒的矛盾。
        limits = _load_ask_user_limits()
        min_opts = limits["min_options_per_question"]
        max_opts = limits["max_options_per_question"]
        return ToolSchema(
            name=ASK_USER_QUESTION_TOOL_NAME,
            description=(
                "向用户提一个结构化问题并等待回答。当你需要用户在几个明确选项间做决定时使用"
                f"（如输出格式、实现方案、是/否确认）。提供 {min_opts}-{max_opts} 个选项，"
                "每个选项带 label 和可选 description；multi_select=true 时允许多选。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "question": {
                        "type": "string",
                        "description": "展示给用户的完整问题文本",
                    },
                    "header": {
                        "type": "string",
                        "description": '可选的短标签（UI 角标，如"输出格式"）',
                    },
                    "options": {
                        "type": "array",
                        "description": f"{min_opts}-{max_opts} 个选项",
                        "items": {
                            "type": "object",
                            "properties": {
                                "label": {
                                    "type": "string",
                                    "description": "选项文本（回传给 agent 的值）",
                                },
                                "description": {
                                    "type": "string",
                                    "description": "选项的补充说明（可选）",
                                },
                            },
                            "required": ["label"],
                        },
                        "minItems": min_opts,
                        "maxItems": max_opts,
                    },
                    "multi_select": {
                        "type": "boolean",
                        "description": "是否允许多选（默认 false）",
                    },
                    "timed": {
                        "type": "boolean",
                        "description": (
                            "可选：定时等待模式（默认 false = 阻塞等待）。"
                            "true 时最多等待 timeout_secs，到期先继续执行；"
                            "用户稍后回答将作为补充消息送达"
                        ),
                    },
                    "timeout_secs": {
                        "type": "integer",
                        "minimum": MIN_TIMED_ASK_TIMEOUT_S,
                        "maximum": MAX_TIMED_ASK_TIMEOUT_S,
                        "description": (
                            f"可选：timed 模式等待秒数（默认 "
                            f"{DEFAULT_TIMED_ASK_TIMEOUT_S}）"
                        ),
                    },
                },
                "required": ["question", "options"],
            },
        )

    def execute(
        self,
        question: str = "",
        header: Optional[str] = None,
        options: Optional[List[Dict[str, Any]]] = None,
        multi_select: bool = False,
        answers: Optional[Sequence[str]] = None,
        custom: Optional[str] = None,
        timed_out: bool = False,
        **kwargs,
    ) -> ToolResult:
        """渲染用户应答为 ToolResult。

        ``answers`` / ``custom`` / ``timed_out`` 由 agent 循环在闸口应答后
        注入；直接调用（无注入）等价于空应答，渲染"用户未回答"软结果。
        ``question`` / ``header`` / ``options`` / ``multi_select`` 是 LLM
        原始参数，渲染阶段仅用于日志（校验已在 run_loop 前置完成）。
        """
        del header, options, multi_select, kwargs  # 渲染阶段不消费
        logger.debug("ask_user_question 渲染应答: question=%r answers=%r", question, answers)
        return render_answer_result(
            answers or (), custom, timed_out=timed_out
        )
