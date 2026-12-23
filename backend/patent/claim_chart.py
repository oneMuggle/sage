# ruff: noqa: UP006, UP007, UP035, UP045
"""权利要求对照表（claim chart，对标 ``patent-chart`` 子技能）。

把独权拆成技术特征行，逐格比对对比文件 / 产品 / 标准：映射 + 证据 + 强弱。
确定性规则：

- 场景 ∈ ``infringement / invalidity / fto / oa``（非法 → ``invalid_scenario``）；
- 映射 ∈ ``相同 / 实质相同 / 不同 / 无对应``；强弱 ∈ ``强 / 中 / 弱 / 无``；
- **空证据不得标强**：``强/中`` 但 ``evidence`` 为空 → 降为 ``弱`` 并记
  ``strong_without_evidence``；``无对应`` 但强弱非 ``无`` → ``mapping_strength_conflict``；
- 输出弱格清单 / 证据缺口与固定免责声明（**不构成法律意见**）。

typing 一律 Py3.8 原生形态（``Dict`` / ``List``）。
"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence

CHART_SCENARIOS = ("infringement", "invalidity", "fto", "oa")
MAPPINGS = ("相同", "实质相同", "不同", "无对应")
STRENGTHS = ("强", "中", "弱", "无")
CHART_DISCLAIMER = "本对照表为技术底稿，不构成法律意见。"

SCENARIO_LABELS = {
    "infringement": "侵权 / EoU 对照",
    "invalidity": "无效对照",
    "fto": "FTO 初筛",
    "oa": "审查答复驳回映射",
}


def evaluate_chart(
    rows: Sequence[Any], scenario: str = "infringement"
) -> Dict[str, Any]:
    """评估对照表：归一化行 + 汇总 + 弱格/缺口 + findings + 免责声明。"""
    scene = str(scenario or "infringement").strip().lower()
    findings: List[Dict[str, str]] = []
    if scene not in CHART_SCENARIOS:
        findings.append(
            {
                "code": "invalid_scenario",
                "detail": f"非法场景 {scenario!r}（支持: {', '.join(CHART_SCENARIOS)}）",
            }
        )
    normalized: List[Dict[str, Any]] = []
    summary = {mapping: 0 for mapping in MAPPINGS}
    weak_cells: List[Dict[str, Any]] = []
    gaps: List[Dict[str, Any]] = []

    for index, raw in enumerate(rows or ()):
        if not isinstance(raw, dict):
            findings.append(
                {"code": "malformed_row", "detail": f"行 {index + 1}: 条目必须是对象"}
            )
            continue
        row = {
            "feature_id": str(raw.get("feature_id") or "").strip(),
            "claim_text": str(raw.get("claim_text") or "").strip(),
            "target": str(raw.get("target") or "").strip(),
            "mapping": str(raw.get("mapping") or "").strip(),
            "evidence": str(raw.get("evidence") or "").strip(),
            "strength": str(raw.get("strength") or "").strip(),
        }
        if row["mapping"] not in MAPPINGS:
            findings.append(
                {
                    "code": "invalid_mapping",
                    "detail": f"行 {index + 1}: 映射 {row['mapping']!r} 非法（须为 相同/实质相同/不同/无对应）",
                }
            )
        if row["strength"] not in STRENGTHS:
            findings.append(
                {
                    "code": "invalid_strength",
                    "detail": f"行 {index + 1}: 强弱 {row['strength']!r} 非法（须为 强/中/弱/无）",
                }
            )
        # 空证据不得标强（强/中 无证据 → 降为 弱）。
        if row["strength"] in ("强", "中") and not row["evidence"]:
            findings.append(
                {
                    "code": "strong_without_evidence",
                    "detail": f"行 {index + 1}: 空证据不得标「{row['strength']}」，已降为「弱」",
                }
            )
            row["strength"] = "弱"
        if row["mapping"] == "无对应" and row["strength"] not in ("无", ""):
            findings.append(
                {
                    "code": "mapping_strength_conflict",
                    "detail": f"行 {index + 1}: 映射为「无对应」时强弱须为「无」",
                }
            )
        if row["mapping"] in summary:
            summary[row["mapping"]] += 1
        if row["strength"] in ("弱", "无") or row["mapping"] == "无对应":
            weak_cells.append(
                {
                    "feature_id": row["feature_id"],
                    "mapping": row["mapping"],
                    "strength": row["strength"],
                }
            )
        if not row["evidence"] and row["mapping"] not in ("", "不同", "无对应"):
            gaps.append(
                {
                    "feature_id": row["feature_id"],
                    "mapping": row["mapping"],
                    "detail": "缺逐格证据",
                }
            )
        normalized.append(row)

    return {
        "scenario": scene,
        "scenario_label": SCENARIO_LABELS.get(scene, scene),
        "rows": normalized,
        "summary": summary,
        "weak_cells": weak_cells,
        "gaps": gaps,
        "findings": findings,
        "disclaimer": CHART_DISCLAIMER,
    }


def render_chart_markdown(
    rows: Sequence[Any], scenario: str = "infringement"
) -> str:
    """渲染对照表 Markdown（标题 + 免责声明 + 表格）。"""
    evaluated = evaluate_chart(rows, scenario)
    lines = [
        f"# 权利要求对照表（{evaluated['scenario_label']}）",
        "",
        f"> {evaluated['disclaimer']}",
        "",
        "| 特征 | 权要原文 | 对比对象 | 映射 | 证据 | 强弱 |",
        "|------|----------|----------|------|------|------|",
    ]
    for row in evaluated["rows"]:
        lines.append(
            "| {} | {} | {} | {} | {} | {} |".format(
                row["feature_id"],
                row["claim_text"],
                row["target"],
                row["mapping"],
                row["evidence"],
                row["strength"],
            )
        )
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "CHART_DISCLAIMER",
    "CHART_SCENARIOS",
    "MAPPINGS",
    "SCENARIO_LABELS",
    "STRENGTHS",
    "evaluate_chart",
    "render_chart_markdown",
]
