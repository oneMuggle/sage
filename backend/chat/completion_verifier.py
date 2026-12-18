"""单 agent 可选 tool-less 完成 verifier（P2，round5 任务规划长尾）。

复用 ``backend.services.goal_verifier`` 模式：

- **tool-less**：verifier 不持有任何工具，只把「用户目标 + 工具调用摘要 +
  最终答复」拼成 prompt 交给 utility LLM 判 complete / incomplete；
- **默认关**：``SAGE_COMPLETION_VERIFIER=1`` 开启（未设置/0 关闭 ——
  对既有 run_loop 行为零变化）；
- **一次提醒，不硬阻断**：只有 ``not is_complete`` 且 ``confidence >= 0.6``
  才构成否决；``run_loop`` 每 run 至多注入一次 system 提醒并继续；
- **fail-open**：开关关闭 / 无目标 / LLM 调用失败 / 响应解析失败一律返回
  None（不注入提醒，不打断主循环）。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

#: 开关环境变量（默认关；1/true/yes/on 开启）。
COMPLETION_VERIFIER_ENV = "SAGE_COMPLETION_VERIFIER"

#: 低于该置信度的 verifier 判断不构成否决。
COMPLETION_VERIFIER_CONFIDENCE_THRESHOLD = 0.6

#: 各输入在 prompt 里的长度上限（有界，避免把整段消息历史灌给 verifier）。
MAX_GOAL_CHARS = 600
MAX_ANSWER_CHARS = 2000
MAX_TOOL_SUMMARY_CHARS = 800
MAX_TOOL_RESULT_SNIPPETS = 3
MAX_TOOL_RESULT_CHARS = 160
MAX_TOOL_NAMES = 12

_TRUTHY = ("1", "true", "yes", "on")
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9]*\s*|\s*```$")


def completion_verifier_enabled() -> bool:
    """开关是否开启（默认关；仅显式 truthy 开启）。"""
    return (
        os.environ.get(COMPLETION_VERIFIER_ENV, "").strip().lower() in _TRUTHY
    )


@dataclass
class CompletionVerdict:
    """verifier 对「用户目标是否真的达成」的判定结果。"""

    is_complete: bool
    confidence: float = 0.0
    reasoning: str = ""
    next_step: str = ""
    source: str = "llm"

    def vetoes(self) -> bool:
        """是否构成对「已完成」的否决（仅高置信 incomplete 才否决）。"""
        return (
            self.source == "llm"
            and not self.is_complete
            and self.confidence >= COMPLETION_VERIFIER_CONFIDENCE_THRESHOLD
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_complete": self.is_complete,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "next_step": self.next_step,
            "source": self.source,
        }


def _content_text(content: Any) -> str:
    """消息 content → 纯文本（兼容字符串与多模态 text 块列表）。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, str):
                if block.strip():
                    parts.append(block)
                continue
            if isinstance(block, dict) and block.get("type") in (
                "text",
                "input_text",
                "output_text",
            ):
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    parts.append(text)
        return "\n".join(parts)
    return ""


def latest_user_goal(messages: Sequence[Any]) -> str:
    """最近一条 user 消息文本（截断有界）；无则空串。"""
    if not messages:
        return ""
    for msg in reversed(list(messages)):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        text = _content_text(msg.get("content")).strip()
        if text:
            return text[:MAX_GOAL_CHARS]
    return ""


def latest_assistant_answer(messages: Sequence[Any]) -> str:
    """最终 assistant 答复文本（跳过带 tool_calls 的中间轮；截断有界）。"""
    if not messages:
        return ""
    for msg in reversed(list(messages)):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        if msg.get("tool_calls"):
            continue
        text = _content_text(msg.get("content")).strip()
        if text:
            return text[:MAX_ANSWER_CHARS]
    return ""


def _iter_tool_call_names(msg: Any) -> List[str]:
    """提取 assistant 消息里 tool_calls 的工具名（兼容 function.name / name）。"""
    if not isinstance(msg, dict) or msg.get("role") != "assistant":
        return []
    calls = msg.get("tool_calls")
    if not isinstance(calls, list):
        return []
    names: List[str] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function")
        raw_name = fn.get("name") if isinstance(fn, dict) else call.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            names.append(raw_name.strip())
    return names


def summarize_tool_usage(messages: Sequence[Any]) -> str:
    """工具调用次数摘要 + 最近几条工具结果节选（有界文本）。"""
    counts: Dict[str, int] = {}
    order: List[str] = []
    for msg in messages or ():
        for name in _iter_tool_call_names(msg):
            if name not in counts:
                order.append(name)
            counts[name] = counts.get(name, 0) + 1
    lines: List[str] = []
    if order:
        shown = order[:MAX_TOOL_NAMES]
        summary = "、".join(f"{name}×{counts[name]}" for name in shown)
        if len(order) > MAX_TOOL_NAMES:
            summary += "（另有其它工具）"
        lines.append(f"工具调用：{summary}")
    else:
        lines.append("工具调用：无")
    snippets: List[str] = []
    for msg in reversed(list(messages or ())):
        if len(snippets) >= MAX_TOOL_RESULT_SNIPPETS:
            break
        if not isinstance(msg, dict) or msg.get("role") != "tool":
            continue
        text = _content_text(msg.get("content")).strip().replace("\n", " ")
        if text:
            snippets.append(text[:MAX_TOOL_RESULT_CHARS])
    if snippets:
        snippets.reverse()
        lines.append("最近工具结果（节选）：")
        for snippet in snippets:
            lines.append(f"- {snippet}")
    return "\n".join(lines)[:MAX_TOOL_SUMMARY_CHARS]


def build_completion_verifier_prompt(
    goal: str, answer: str, tool_summary: str = ""
) -> str:
    """构造完成度审计 prompt（只给目标 + 工具摘要 + 最终答复）。"""
    goal_text = (goal or "").strip()[:MAX_GOAL_CHARS] or "（未提供目标）"
    answer_text = (answer or "").strip()[:MAX_ANSWER_CHARS] or "（无最终答复）"
    tool_text = (
        (tool_summary or "").strip()[:MAX_TOOL_SUMMARY_CHARS] or "工具调用：无"
    )
    return f"""你是单 agent 对话的完成度审计员（tool-less，不持有任何工具）。请只依据下面给出的用户目标、工具调用摘要与最终答复，判断用户目标是否真的达成。

## 用户目标
{goal_text}

## 工具调用摘要
{tool_text}

## 最终答复（节选）
{answer_text}

## 判定规则
1. 目标属于执行/修改/产出类任务时：核对最终答复与工具摘要是否给出可核查的完成结果；只给出计划或承诺而未见执行、遗漏关键要求 → 判 incomplete。
2. 目标属于问答/解释类时：最终答复直接覆盖所问即可判 complete，不要苛求额外动作。
3. 证据不足以判断时，把 confidence 给到 0.6 以下 —— 弱判断不会触发提醒。
4. 不要因为"看起来差不多"就判 complete；也不要在答复其实已满足目标时苛求。
5. 判 incomplete 时，next_step 用一句话写出最关键的下一步；判 complete 时留空。

只输出下面这个 JSON，不要任何额外文字：
{{"is_complete": true, "confidence": 0.0, "reasoning": "一句话理由", "next_step": ""}}"""


def _clamp_confidence(value: Any) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.5
    if not math.isfinite(confidence):
        return 0.5
    return max(0.0, min(1.0, confidence))


def _coerce_bool(value: Any) -> Optional[bool]:
    """严格布尔解析：bool 原样；"true"/"false" 等字符串显式转换；其余 None。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("true", "yes", "1"):
            return True
        if lowered in ("false", "no", "0"):
            return False
    return None


def _extract_json_object(text: str) -> Any:
    """从文本提取首个可解析的 JSON 对象（容忍围栏外说明文本与尾部花括号）。"""
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        pass
    decoder = json.JSONDecoder()
    start = text.find("{")
    while start != -1:
        try:
            payload, _ = decoder.raw_decode(text[start:])
        except (TypeError, ValueError):
            payload = None
        if isinstance(payload, dict):
            return payload
        start = text.find("{", start + 1)
    return None


def parse_completion_verdict(raw: Any) -> Optional[CompletionVerdict]:
    """解析 verifier 的 JSON 响应；解析不出来返回 None（fail-open）。"""
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    text = _FENCE_RE.sub("", text).strip()

    payload = _extract_json_object(text)
    if not isinstance(payload, dict) or "is_complete" not in payload:
        logger.info("CompletionVerifier: 无法解析 verifier 响应，跳过提醒")
        return None
    is_complete = _coerce_bool(payload.get("is_complete"))
    if is_complete is None:
        logger.info("CompletionVerifier: is_complete 非法，跳过提醒")
        return None
    return CompletionVerdict(
        is_complete=is_complete,
        confidence=_clamp_confidence(payload.get("confidence")),
        reasoning=str(payload.get("reasoning") or "").strip()[:300],
        next_step=str(payload.get("next_step") or "").strip()[:200],
        source="llm",
    )


async def verify_completion(
    goal: str,
    answer: str,
    tool_summary: str = "",
    *,
    complete: Optional[Callable[[str], Awaitable[Any]]] = None,
) -> Optional[CompletionVerdict]:
    """调用 tool-less verifier 判定目标是否达成；任何异常返回 None。"""
    prompt = build_completion_verifier_prompt(goal, answer, tool_summary)
    raw: Any = None
    try:
        if complete is not None:
            raw = await complete(prompt)
        else:
            from backend.orchestration.llm_factory import complete_utility

            raw = await complete_utility(prompt, task_type="classification")
    except Exception as exc:  # noqa: BLE001 — fail-open：调用失败不提醒
        logger.info("CompletionVerifier: verifier 调用失败，跳过提醒: %s", exc)
        return None
    return parse_completion_verdict(raw)


def build_completion_nudge(verdict: CompletionVerdict) -> str:
    """verifier 否决 → run_loop 注入的 system 提醒文本（不硬阻断）。"""
    reasoning = verdict.reasoning or "当前答复未能证明用户目标已达成"
    next_step = verdict.next_step or "补全目标中尚未完成的部分并给出可核查结果"
    return (
        "收尾闸门（完成度 verifier）：独立审计判断当前答复尚未完全达成用户目标"
        f"（置信度 {verdict.confidence:.2f}）。理由：{reasoning}。"
        f"建议下一步：{next_step}。请继续处理并补全；"
        "若确认目标无法完成或无需继续，请在回复中明确说明原因与已尝试过的步骤。"
    )


async def build_completion_verifier_reminder(
    messages: Sequence[Any],
    *,
    complete: Optional[Callable[[str], Awaitable[Any]]] = None,
) -> Optional[str]:
    """run_loop 收尾：开关开启且 verifier 高置信否决时返回提醒文本。"""
    if not completion_verifier_enabled():
        return None
    try:
        goal = latest_user_goal(messages)
        if not goal:
            return None
        answer = latest_assistant_answer(messages)
        tool_summary = summarize_tool_usage(messages)
    except Exception:  # noqa: BLE001 — 解析失败按无提醒（增强项）
        logger.debug("CompletionVerifier: 消息解析失败", exc_info=True)
        return None
    verdict = await verify_completion(
        goal, answer, tool_summary, complete=complete
    )
    if verdict is None or not verdict.vetoes():
        return None
    return build_completion_nudge(verdict)


__all__ = [
    "COMPLETION_VERIFIER_CONFIDENCE_THRESHOLD",
    "COMPLETION_VERIFIER_ENV",
    "CompletionVerdict",
    "build_completion_nudge",
    "build_completion_verifier_prompt",
    "build_completion_verifier_reminder",
    "completion_verifier_enabled",
    "latest_assistant_answer",
    "latest_user_goal",
    "parse_completion_verdict",
    "summarize_tool_usage",
    "verify_completion",
]
