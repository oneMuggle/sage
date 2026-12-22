# ruff: noqa: UP006, UP007, UP035, UP045
"""SxS 成对评测（P2-2 ③，对标 PaperOrchestra ``autoraters/sxs_paper_quality.py``）。

正反两序成对评测（counter position bias）：

1. 第一轮：A=left，B=right → judge 给 ``winner ∈ {A, B, tie}``；
2. 第二轮：A=right，B=left（交换）→ 同一 rubric 再判一次；
3. ``aggregate_sxs`` 把两轮标签映射回 left/right：
   - 两轮都指向同一侧 → 该侧胜（consistent=True）；
   - 否则 → tie；若两轮都选了同一个**标签**（都 A 或都 B）→ ``position_bias=True``。

确定性：judge_call 注入（测试用 fake judge）；解析宽容（围栏 / 大小写）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional``）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List

SXS_WINNER_A = "A"
SXS_WINNER_B = "B"
SXS_TIE = "tie"
_VALID_LABELS = {"a": SXS_WINNER_A, "b": SXS_WINNER_B, "tie": SXS_TIE}
_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")
MAX_REASON_CHARS = 500

_SXS_SYSTEM = (
    "你是学术写作评测员。按给定 rubric 对两篇稿件 A / B 做对照比较。\n"
    "只输出一个严格 JSON 对象（不要 markdown 代码块，不要额外解释）：\n"
    '{"winner": "A" | "B" | "tie", "reason": "<一句话理由>"}'
)


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def build_sxs_messages(
    left_draft: str,
    right_draft: str,
    rubric: str,
    *,
    swapped: bool = False,
) -> List[Dict[str, str]]:
    """构造 SxS 裁判 messages；``swapped=True`` 时 A=right、B=left。"""
    first, second = (
        (right_draft, left_draft) if swapped else (left_draft, right_draft)
    )
    user = (
        f"## Rubric\n\n{rubric or ''}\n\n"
        f"## 稿件 A\n\n{first or ''}\n\n"
        f"## 稿件 B\n\n{second or ''}\n\n"
        "输出 JSON："
    )
    return [
        {"role": "system", "content": _SXS_SYSTEM},
        {"role": "user", "content": user},
    ]


def parse_sxs_verdict(raw: str) -> Dict[str, Any]:
    """解析 judge 输出；非法 → winner=tie 且带 error（不抛异常）。"""
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        return {"winner": SXS_TIE, "reason": "", "error": f"parse_error: {exc}"}
    if not isinstance(data, dict):
        return {
            "winner": SXS_TIE,
            "reason": "",
            "error": "parse_error: 输出 JSON 必须是对象",
        }
    label = str(data.get("winner") or "").strip().lower()
    if label not in _VALID_LABELS:
        return {
            "winner": SXS_TIE,
            "reason": "",
            "error": f"invalid_winner: {label or '(empty)'}",
        }
    reason = str(data.get("reason") or "").strip()[:MAX_REASON_CHARS]
    return {"winner": _VALID_LABELS[label], "reason": reason, "error": ""}


def aggregate_sxs(winner_first: str, winner_second: str) -> Dict[str, Any]:
    """两轮（正序 / 反序）标签 → 对 left/right 的偏好。

    first：A=left、B=right；second（交换后）：A=right、B=left。
    """
    side_map_first = {"A": "left", "B": "right", "tie": "tie"}
    side_map_second = {"A": "right", "B": "left", "tie": "tie"}
    first_side = side_map_first.get(str(winner_first), "tie")
    second_side = side_map_second.get(str(winner_second), "tie")
    if first_side != "tie" and first_side == second_side:
        return {
            "winner": first_side,
            "consistent": True,
            "position_bias": False,
        }
    position_bias = (
        winner_first == winner_second and winner_first in ("A", "B")
    )
    return {
        "winner": "tie",
        "consistent": False,
        "position_bias": bool(position_bias),
    }


async def run_sxs_pair(
    left_draft: str,
    right_draft: str,
    judge_call: Callable[[List[Dict[str, str]]], Any],
    *,
    rubric: str = "",
) -> Dict[str, Any]:
    """正反两序成对评测；返回 {winner, consistent, position_bias, rounds}。"""
    rounds: List[Dict[str, Any]] = []
    labels: List[str] = []
    for swapped in (False, True):
        messages = build_sxs_messages(
            left_draft, right_draft, rubric, swapped=swapped
        )
        try:
            raw = await judge_call(messages)
            parsed = parse_sxs_verdict(str(raw or ""))
        except Exception as exc:  # noqa: BLE001 — judge 失败 → tie + error
            parsed = {
                "winner": SXS_TIE,
                "reason": "",
                "error": f"judge_error: {exc}",
            }
        rounds.append({"swapped": swapped, **parsed})
        labels.append(parsed["winner"])
    aggregate = aggregate_sxs(labels[0], labels[1])
    return {**aggregate, "rounds": rounds}


__all__ = [
    "SXS_TIE",
    "SXS_WINNER_A",
    "SXS_WINNER_B",
    "aggregate_sxs",
    "build_sxs_messages",
    "parse_sxs_verdict",
    "run_sxs_pair",
]
