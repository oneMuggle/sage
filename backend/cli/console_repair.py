"""Agentic 修复的提示词与复检摘要（纯函数，便于测试）。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+|api[_-]?key\s*[=:]\s*\S+)",
    re.IGNORECASE,
)

_MAX_MESSAGE_CHARS = 300
_MAX_HINT_CHARS = 200


def _scrub(text: Any, limit: int) -> str:
    value = "" if text is None else str(text).replace("\n", " ")
    value = _SECRET_RE.sub("***", value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def collect_results() -> List[Any]:
    """运行 doctor 全量只读检查（与 doctor CLI 同口径）。"""
    from backend.cli import doctor as doctor_mod

    doctor_mod._import_all_checks()
    return [doctor_mod._run_one(cls) for cls in doctor_mod.ALL_CHECKS]


def _safe_action_lines() -> List[str]:
    try:
        from backend.services.rescue import remediation

        registry = remediation.build_registry()
    except Exception:  # noqa: BLE001 — 提示词构建失败不影响诊断
        return []
    return [
        f"- {item.check_name}: {item.description}（风险 {item.risk}）"
        for item in registry.values()
    ]


def build_repair_prompt(
    results: List[Any],
    *,
    symptom: Optional[str] = None,
    max_items: int = 15,
) -> str:
    """把 doctor 结果与安全动作目录组装成修复顾问提示词。"""
    from backend.cli.doctor import Severity

    critical = [result for result in results if result.severity == Severity.CRITICAL]
    warn = [result for result in results if result.severity == Severity.WARN]
    info = [result for result in results if result.severity == Severity.INFO]

    lines: List[str] = [
        "你是 Sage 的终端修复顾问。用户的前端可能无法启动，当前正在终端排障。",
    ]
    if symptom:
        lines.append(f"用户症状：{_scrub(symptom, 300)}")
    lines.append(
        f"doctor 摘要：共 {len(results)} 项（CRITICAL {len(critical)}，"
        f"WARN {len(warn)}，INFO {len(info)}）。"
    )

    for title, items in (("CRITICAL 检查", critical), ("WARN 检查", warn)):
        if not items:
            continue
        lines.append(f"{title}：")
        for result in items[:max_items]:
            lines.append(
                f"- {result.name}: {_scrub(result.message, _MAX_MESSAGE_CHARS)}"
            )
            if result.fix_hint:
                lines.append(f"  修复提示: {_scrub(result.fix_hint, _MAX_HINT_CHARS)}")
        if len(items) > max_items:
            lines.append(f"- …（另有 {len(items) - max_items} 项）")

    lines.append("可用的已注册安全动作（执行需用户逐项确认）：")
    action_lines = _safe_action_lines()
    lines.extend(action_lines or ["（无）"])
    lines.extend(
        [
            "请按以下要求回答：",
            "1. 先用一两句话给出最可能的根因；",
            "2. 给出按顺序、可操作的修复步骤（编号），命令放在代码块中；",
            "3. 需要时先调用只读诊断工具核实；不要自行执行破坏性命令，也不要输出任何密钥；",
            "4. 最后说明如何验证已修复（例如 sage doctor --explain）。",
        ]
    )
    return "\n".join(lines)


def summarize_before_after(before: List[Any], after: List[Any]) -> str:
    """生成修复前后的确定性复检摘要。"""
    from backend.cli.doctor import Severity

    def counts(results: List[Any]) -> Dict[str, int]:
        return {
            "critical": sum(
                1 for result in results if result.severity == Severity.CRITICAL
            ),
            "warn": sum(1 for result in results if result.severity == Severity.WARN),
        }

    before_counts = counts(before)
    after_counts = counts(after)
    before_bad = {
        result.name for result in before if result.severity != Severity.INFO
    }
    after_bad = {
        result.name for result in after if result.severity != Severity.INFO
    }
    resolved = sorted(before_bad - after_bad)
    remaining = sorted(after_bad)

    lines = [
        "复检摘要："
        f"CRITICAL {before_counts['critical']}→{after_counts['critical']}，"
        f"WARN {before_counts['warn']}→{after_counts['warn']}。"
    ]
    if resolved:
        lines.append("已消失: " + ", ".join(resolved))
    if remaining:
        lines.append("仍存在: " + ", ".join(remaining))
    if not resolved and not remaining:
        lines.append("未发现需要处理的问题。")
    return "\n".join(lines)
