"""过程记录（Process Record）：确定性过程日志 + 修订/审稿轨迹 + 可选 AI 自省摘要。

对标 ARS Stage 6 Process Summary（Paper Creation Process Record + AI Self-Reflection）：
由已持久化的流水线事实确定性拼装（不调 LLM）——
``research_pipelines`` / ``research_pipeline_checkpoints``（阶段/状态/用户决策/备注/轮次/时间）
与产物链 ``research_pipeline_artifacts``（stage/kind/path/metadata/时间），产出：

- 阶段过程日志（按阶段列 checkpoint，含确认/跳过/备注/轮次）；
- 时间线（checkpoint 创建/确认/跳过 + 产物登记，按时间升序，上限 200 条）；
- 过程统计与修订/审稿轨迹（返工 checkpoint 数、跳过列表、修订轮次、审稿报告决策序列、
  完整性报告数、产物计数）；
- ``render_process_record_markdown`` 渲染五节 Markdown；
- 可选 AI 自省摘要（``generate_reflection``）：LLM 严格 JSON，只依据给定事实不编造。

设计取舍：不新增第 10 个状态机阶段（保持 9 阶段状态机 / 前端门禁 / 护照合同稳定），
以定稿阶段「过程记录」交付物落地。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .models import PIPELINE_STAGE_ORDER, PipelineState

MAX_TIMELINE_EVENTS = 200
#: 时间线超限时保留头部/尾部事件条数（中间以一条 truncated 事件占位）。
MAX_TIMELINE_HEAD = 66
#: 过程记录明细保留的最近产物条数（统计仍覆盖全部产物）。
MAX_RECORD_ARTIFACTS = 200
#: review_decisions 序列保留的最近条数。
MAX_REVIEW_DECISIONS = 20
#: 送入 AI 自省 prompt 的事实条目上限 / 单条备注截断长度。
MAX_FACTS_CHECKPOINTS = 80
MAX_FACTS_ARTIFACTS = 50
MAX_FACT_NOTE_CHARS = 200
MAX_REFLECTION_ITEMS = 8
MAX_REFLECTION_ITEM_CHARS = 300
MAX_REFLECTION_SUMMARY_CHARS = 1000
PROMPT_FACTS_LIMIT = 4000

_FENCE_PREFIX_RE = re.compile(r"^```\s*(?:json)?\s*", re.IGNORECASE)
_FENCE_SUFFIX_RE = re.compile(r"\s*```\s*$")


class ReflectionParseError(ValueError):
    """AI 自省摘要输出不合法（严格 JSON 协议）。"""


SYSTEM_PROCESS_REFLECTION = (
    "你是一位科研流程记录助手。根据给定的事实摘要（流水线阶段 checkpoint、产物链统计、"
    "审稿与完整性报告计数），撰写「AI 自省摘要」。\n"
    "硬约束：\n"
    "1. 只能依据给定事实，不得编造不存在的事件、数字或结论；某项无记录时写「无记录」\n"
    "2. 诚实指出流程中暴露的问题（如完整性/审稿的负面结论、返工与跳过、待确认 checkpoint）\n"
    "3. 严格 JSON（不要 markdown 代码块，不要额外解释）：\n"
    '{"behavior_summary": "<一两句总体行为概述>", '
    '"what_ai_did_well": ["..."], "what_ai_got_wrong": ["..."], "suggestions": ["..."]}\n'
)


def _iso(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _checkpoint_dict(cp: Any) -> Dict[str, Any]:
    return {
        "status": cp.status.value,
        "user_decision": cp.user_decision,
        "note": cp.note,
        "revision_round": cp.revision_round,
        "created_at": _iso(cp.created_at),
        "confirmed_at": _iso(cp.confirmed_at) if cp.confirmed_at else None,
    }


def build_process_record(
    state: PipelineState,
    artifacts: Sequence[Any],
    generated_at: Optional[datetime] = None,
) -> Dict[str, Any]:
    """由流水线状态 + 产物链确定性构建过程记录（不调 LLM）。"""
    now = generated_at or datetime.now(timezone.utc)  # noqa: UP017
    order_index = {stage.value: idx for idx, stage in enumerate(PIPELINE_STAGE_ORDER)}
    stage_entries: Dict[str, Dict[str, Any]] = {}

    def _stage_entry(stage_value: str) -> Dict[str, Any]:
        entry = stage_entries.get(stage_value)
        if entry is None:
            entry = {
                "stage": stage_value,
                "order": order_index.get(stage_value, len(order_index)),
                "checkpoints": [],
                "artifact_count": 0,
            }
            stage_entries[stage_value] = entry
        return entry

    timeline_events: List[Tuple[str, int, Dict[str, Any]]] = []
    seq = 0
    for cp in state.checkpoints or ():
        stage_value = cp.stage.value
        entry = _stage_entry(stage_value)
        entry["checkpoints"].append(_checkpoint_dict(cp))
        created_at = _iso(cp.created_at)
        seq += 1
        timeline_events.append(
            (
                created_at,
                seq,
                {
                    "at": created_at,
                    "kind": "checkpoint_created",
                    "stage": stage_value,
                    "summary": f"阶段 {stage_value} checkpoint（{cp.status.value}）",
                },
            )
        )
        if cp.confirmed_at is not None:
            confirmed_at = _iso(cp.confirmed_at)
            detail = cp.user_decision or (
                "跳过" if cp.status.value == "skipped" else "确认"
            )
            if cp.note:
                detail = f"{detail}：{cp.note}"
            seq += 1
            timeline_events.append(
                (
                    confirmed_at,
                    seq,
                    {
                        "at": confirmed_at,
                        "kind": f"checkpoint_{cp.status.value}",
                        "stage": stage_value,
                        "summary": f"阶段 {stage_value} {detail}",
                    },
                )
            )

    # 产物仓储按最新在前返回（DESC 顺序）：统一按 created_at 升序（同刻保持传入序）
    # 再收集决策序列 / 明细 / 时间线，保证时序语义一致。
    indexed_artifacts = list(enumerate(artifacts))
    indexed_artifacts.sort(
        key=lambda pair: (str(pair[1].created_at or ""), pair[0])
    )
    ordered_artifacts = [art for _idx, art in indexed_artifacts]

    artifact_counts: Dict[str, int] = {}
    all_decisions: List[str] = []
    for art in ordered_artifacts:
        stage_value = str(art.stage)
        entry = _stage_entry(stage_value)
        entry["artifact_count"] += 1
        artifact_counts[art.kind] = artifact_counts.get(art.kind, 0) + 1
        if art.kind == "review_report":
            decision = (art.metadata or {}).get("decision")
            if isinstance(decision, str) and decision:
                all_decisions.append(decision)

    # 明细与时间线只保留最近 MAX_RECORD_ARTIFACTS 条（统计仍覆盖全部产物）。
    kept_artifacts = ordered_artifacts[-MAX_RECORD_ARTIFACTS:]
    artifact_rows: List[Dict[str, Any]] = []
    for art in kept_artifacts:
        stage_value = str(art.stage)
        created_at = str(art.created_at or "")
        metadata = dict(art.metadata or {})
        artifact_rows.append(
            {
                "stage": stage_value,
                "kind": art.kind,
                "path": art.path,
                "metadata": metadata,
                "created_at": created_at,
            }
        )
        seq += 1
        detail = f"登记产物 {art.kind}"
        if art.path:
            detail += f"（{art.path}）"
        timeline_events.append(
            (
                created_at,
                seq,
                {
                    "at": created_at,
                    "kind": "artifact",
                    "stage": stage_value,
                    "summary": detail,
                },
            )
        )

    timeline_events.sort(key=lambda item: (item[0] or "", item[1]))
    ordered_events = [event for _at, _seq, event in timeline_events]
    if len(ordered_events) > MAX_TIMELINE_EVENTS:
        head = MAX_TIMELINE_HEAD
        tail = MAX_TIMELINE_EVENTS - head - 1
        omitted = len(ordered_events) - head - tail
        timeline = (
            ordered_events[:head]
            + [
                {
                    "at": "",
                    "kind": "truncated",
                    "stage": "",
                    "summary": f"（省略中间 {omitted} 条事件）",
                }
            ]
            + ordered_events[-tail:]
        )
    else:
        timeline = ordered_events

    stages = sorted(
        stage_entries.values(), key=lambda entry: (entry["order"], entry["stage"])
    )

    failure_mode_audit = _build_failure_mode_audit(ordered_artifacts)

    checkpoints_total = len(state.checkpoints or ())
    confirmed = sum(
        1 for cp in state.checkpoints or () if cp.status.value == "confirmed"
    )
    skipped = sum(1 for cp in state.checkpoints or () if cp.status.value == "skipped")
    pending = sum(1 for cp in state.checkpoints or () if cp.status.value == "pending")
    rework = sum(
        max(0, len(entry["checkpoints"]) - 1)
        for entry in stage_entries.values()
        if entry["checkpoints"]
    )
    skips = [
        {"stage": cp.stage.value, "note": cp.note or ""}
        for cp in state.checkpoints or ()
        if cp.status.value == "skipped"
    ]
    statistics = {
        "stages_visited": len(stage_entries),
        "checkpoints_total": checkpoints_total,
        "checkpoints_confirmed": confirmed,
        "checkpoints_skipped": skipped,
        "checkpoints_pending": pending,
        "rework_checkpoints": rework,
        "skips": skips,
        "revision_round": state.revision_round,
        "max_revision_rounds": state.max_revision_rounds,
        "auto_advance": state.auto_advance,
        "review_reports": artifact_counts.get("review_report", 0),
        "review_decisions": all_decisions[-MAX_REVIEW_DECISIONS:],
        "integrity_reports": artifact_counts.get("integrity_report", 0),
        "artifact_counts": {
            key: artifact_counts[key] for key in sorted(artifact_counts)
        },
        "artifacts_total": len(ordered_artifacts),
    }
    return {
        "project_id": state.project_id,
        "generated_at": _iso(now),
        "pipeline": {
            "current_stage": state.current_stage.value,
            "status": state.status.value,
            "revision_round": state.revision_round,
            "created_at": _iso(state.created_at),
            "updated_at": _iso(state.updated_at),
        },
        "stages": stages,
        "timeline": timeline,
        "artifacts": artifact_rows,
        "statistics": statistics,
        "failure_mode_audit": failure_mode_audit,
        "reflection": None,
    }


def _build_failure_mode_audit(ordered_artifacts: Sequence[Any]) -> Dict[str, Any]:
    """按阶段聚合最新一份 ``integrity_report`` 产物审计摘要（含 overrides/待裁定）。"""
    latest: Dict[str, Dict[str, Any]] = {}
    for art in ordered_artifacts:
        if getattr(art, "kind", "") != "integrity_report":
            continue
        meta = dict(getattr(art, "metadata", None) or {})
        stage = str(getattr(art, "stage", "") or meta.get("stage") or "")
        if not stage:
            continue
        verdicts = {
            str(item.get("mode")): str(item.get("verdict"))
            for item in meta.get("results") or ()
            if isinstance(item, dict) and item.get("mode")
        }
        latest[stage] = {
            "stage": stage,
            "passed": bool(meta.get("passed")),
            "strict": bool(meta.get("strict")),
            "recorded_at": str(getattr(art, "created_at", "") or ""),
            "verdicts": verdicts,
            "overrides": [
                {
                    "mode": str(item.get("mode")),
                    "action": str(item.get("action")),
                    "reason": str(item.get("reason") or ""),
                    "decided_at": str(item.get("decided_at") or ""),
                }
                for item in meta.get("overrides") or ()
                if isinstance(item, dict)
            ],
            "pending_modes": [str(m) for m in meta.get("pending_modes") or ()],
            "failure_modes": [str(m) for m in meta.get("failure_modes") or ()],
        }
    order = {"pre_integrity": 0, "post_integrity": 1}
    stage_rows = [
        latest[stage]
        for stage in sorted(
            latest, key=lambda s: (order.get(s, len(order)), s)
        )
    ]
    return {"stages": stage_rows}


def _cell(value: Any) -> str:
    text = "—" if value is None or value == "" else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip()


def _inline(value: Any) -> str:
    """列表行内联文本：折叠换行，避免用户备注破坏 Markdown 列表结构。"""
    text = "" if value is None else str(value)
    return " ".join(text.splitlines()).strip()


def render_process_record_markdown(record: Dict[str, Any]) -> str:
    """把过程记录渲染为 Markdown（五节：阶段过程日志 / 修订与审稿轨迹 / 产物链 /
    时间线 / AI 自省摘要）。纯函数、确定性。"""
    pipeline = record.get("pipeline") or {}
    stats = record.get("statistics") or {}
    lines: List[str] = [
        "# 论文创建过程记录",
        "",
        "- 项目：{}".format(record.get("project_id", "—")),
        "- 生成时间：{}".format(record.get("generated_at", "—")),
        "- 当前阶段：{} · 流水线状态：{} · 修订轮次：{}".format(
            pipeline.get("current_stage", "—"),
            pipeline.get("status", "—"),
            pipeline.get("revision_round", 0),
        ),
        "",
        "## 一、阶段过程日志",
        "",
    ]
    stages = record.get("stages") or []
    has_checkpoints = any(entry.get("checkpoints") for entry in stages)
    if has_checkpoints:
        lines.append("| 阶段 | 状态 | 用户决策 | 备注 | 轮次 | 记录时间 | 确认时间 |")
        lines.append("|---|---|---|---|---|---|---|")
        for entry in stages:
            stage_value = entry.get("stage", "")
            for cp in entry.get("checkpoints") or []:
                lines.append(
                    "| {} | {} | {} | {} | {} | {} | {} |".format(
                        _cell(stage_value),
                        _cell(cp.get("status")),
                        _cell(cp.get("user_decision")),
                        _cell(cp.get("note")),
                        _cell(cp.get("revision_round")),
                        _cell(cp.get("created_at")),
                        _cell(cp.get("confirmed_at")),
                    )
                )
    else:
        lines.append("（尚无阶段 checkpoint 记录）")

    skips = stats.get("skips") or []
    skip_text = (
        "、".join(
            "{}（{}）".format(
                _inline(item.get("stage")), _inline(item.get("note") or "无备注")
            )
            for item in skips
        )
        if skips
        else "无"
    )
    decisions = "、".join(_inline(item) for item in stats.get("review_decisions") or []) or "—"
    lines += [
        "",
        "## 二、修订与审稿轨迹",
        "",
        "- checkpoint：共 {}（确认 {} / 跳过 {} / 待处理 {}）".format(
            stats.get("checkpoints_total", 0),
            stats.get("checkpoints_confirmed", 0),
            stats.get("checkpoints_skipped", 0),
            stats.get("checkpoints_pending", 0),
        ),
        "- 修订轮次：{}".format(stats.get("revision_round", 0)),
        "- 返工 checkpoint 数：{}".format(stats.get("rework_checkpoints", 0)),
        f"- 跳过阶段：{skip_text}",
        "- 审稿报告：{} 份；决策序列：{}".format(
            stats.get("review_reports", 0), decisions
        ),
        "- 完整性报告：{} 份".format(stats.get("integrity_reports", 0)),
        "- 产物总数：{}".format(stats.get("artifacts_total", 0)),
        "",
        "## 三、产物链",
        "",
    ]
    artifacts = record.get("artifacts") or []
    artifacts_total = stats.get("artifacts_total", len(artifacts))
    if artifacts:
        if artifacts_total > len(artifacts):
            lines.append(
                f"（仅列出最近 {len(artifacts)} 条，共 {artifacts_total} 条）"
            )
        for item in artifacts:
            lines.append(
                "- {} · {}/{} · {}".format(
                    _inline(item.get("created_at") or "—"),
                    _inline(item.get("stage")),
                    _inline(item.get("kind")),
                    _inline(item.get("path") or "—"),
                )
            )
    else:
        lines.append("（尚无产物记录）")

    lines += ["", "## 四、时间线", ""]
    timeline = record.get("timeline") or []
    if timeline:
        for event in timeline:
            lines.append(
                "- {} · {}".format(
                    _inline(event.get("at") or "—"),
                    _inline(event.get("summary") or event.get("kind")),
                )
            )
    else:
        lines.append("（暂无事件）")

    lines += ["", "## 五、AI 自省摘要", ""]
    reflection = record.get("reflection")
    if reflection:
        lines.append(
            "**行为概述**：{}".format(_inline(reflection.get("behavior_summary", "")))
        )
        for title, key in (
            ("做得好的", "what_ai_did_well"),
            ("不足与偏差", "what_ai_got_wrong"),
            ("建议", "suggestions"),
        ):
            lines += ["", f"**{title}**："]
            items = reflection.get(key) or []
            if items:
                lines.extend(f"- {_inline(item)}" for item in items)
            else:
                lines.append("- 无记录")
        lines += [
            "",
            "> 以上摘要由 AI 基于上方过程记录生成，请结合人工判断阅读。",
        ]
    else:
        lines.append("（尚未生成 AI 自省摘要）")

    lines += ["", "## 六、失败模式审计日志（Failure Mode Audit Log）", ""]
    audit_stages = (record.get("failure_mode_audit") or {}).get("stages") or []
    if audit_stages:
        for entry in audit_stages:
            verdict_text = (
                "、".join(
                    f"{mode}={verdict}"
                    for mode, verdict in sorted(
                        (entry.get("verdicts") or {}).items()
                    )
                )
                or "—"
            )
            lines.append(
                "- {}（{}）：{}；结论 {}；待裁定 {}".format(
                    _inline(entry.get("stage")),
                    _inline(entry.get("recorded_at") or "—"),
                    verdict_text,
                    "通过" if entry.get("passed") else "未通过",
                    "、".join(entry.get("pending_modes") or []) or "无",
                )
            )
            for override in entry.get("overrides") or []:
                lines.append(
                    "  - 人工裁定 {} · {} · 理由：{} · {}".format(
                        _inline(override.get("mode")),
                        _inline(override.get("action")),
                        _inline(override.get("reason") or "—"),
                        _inline(override.get("decided_at") or "—"),
                    )
                )  # noqa: UP032 — 多占位符 format 可读性更好
    else:
        lines.append("（尚无完整性检查审计记录）")
    return "\n".join(lines).rstrip() + "\n"


def build_reflection_prompt(record: Dict[str, Any]) -> str:
    """把确定性过程记录压缩为事实摘要，拼成 AI 自省 prompt。

    在 ``PROMPT_FACTS_LIMIT`` 预算内逐条添加 checkpoints / artifacts，任何
    裁剪都在条目边界完成（始终输出合法 JSON，并带 ``truncated`` 标记）。
    """
    checkpoints_all: List[Dict[str, Any]] = []
    for entry in record.get("stages") or []:
        for cp in entry.get("checkpoints") or []:
            note = cp.get("note")
            checkpoints_all.append(
                {
                    "stage": entry.get("stage"),
                    "status": cp.get("status"),
                    "user_decision": cp.get("user_decision"),
                    "note": (
                        str(note)[:MAX_FACT_NOTE_CHARS] if note is not None else None
                    ),
                    "revision_round": cp.get("revision_round"),
                }
            )
    checkpoints_all = checkpoints_all[:MAX_FACTS_CHECKPOINTS]
    artifacts_all = [
        {"stage": item.get("stage"), "kind": item.get("kind")}
        for item in (record.get("artifacts") or [])[:MAX_FACTS_ARTIFACTS]
    ]
    facts: Dict[str, Any] = {
        "pipeline": record.get("pipeline") or {},
        "statistics": record.get("statistics") or {},
        "checkpoints": [],
        "artifacts": [],
        "truncated": False,
    }

    def _size() -> int:
        return len(json.dumps(facts, ensure_ascii=False))

    for item in checkpoints_all:
        facts["checkpoints"].append(item)
        if _size() > PROMPT_FACTS_LIMIT:
            facts["checkpoints"].pop()
            facts["truncated"] = True
            break
    if len(facts["checkpoints"]) < len(checkpoints_all):
        facts["truncated"] = True
    for item in artifacts_all:
        facts["artifacts"].append(item)
        if _size() > PROMPT_FACTS_LIMIT:
            facts["artifacts"].pop()
            facts["truncated"] = True
            break
    if len(facts["artifacts"]) < len(artifacts_all):
        facts["truncated"] = True
    if _size() > PROMPT_FACTS_LIMIT:
        # 极端情况（base 事实本身超预算）：降级为最小事实，仍保持合法 JSON。
        facts = {
            "pipeline": {},
            "statistics": {},
            "checkpoints": [],
            "artifacts": [],
            "truncated": True,
        }
    return (
        SYSTEM_PROCESS_REFLECTION
        + "\n\n事实摘要（JSON）：\n"
        + json.dumps(facts, ensure_ascii=False)
    )


def _strip_json_fence(text: str) -> str:
    stripped = (text or "").strip()
    stripped = _FENCE_PREFIX_RE.sub("", stripped)
    stripped = _FENCE_SUFFIX_RE.sub("", stripped)
    return stripped.strip()


def _parse_str_items(raw: Any, field: str) -> List[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ReflectionParseError(f"{field} 必须是字符串数组")
    items: List[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if not text:
            continue
        items.append(text[:MAX_REFLECTION_ITEM_CHARS])
        if len(items) >= MAX_REFLECTION_ITEMS:
            break
    return items


def parse_reflection(raw: str) -> Dict[str, Any]:
    """严格 JSON 解析 AI 自省摘要（容忍 ```json 围栏）；非法形状抛 ReflectionParseError。"""
    text = _strip_json_fence(raw)
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as exc:
        raise ReflectionParseError(f"自省摘要 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise ReflectionParseError("自省摘要 JSON 必须是对象")
    summary = data.get("behavior_summary")
    if not isinstance(summary, str) or not summary.strip():
        raise ReflectionParseError("behavior_summary 必须是非空字符串")
    return {
        "behavior_summary": summary.strip()[:MAX_REFLECTION_SUMMARY_CHARS],
        "what_ai_did_well": _parse_str_items(
            data.get("what_ai_did_well"), "what_ai_did_well"
        ),
        "what_ai_got_wrong": _parse_str_items(
            data.get("what_ai_got_wrong"), "what_ai_got_wrong"
        ),
        "suggestions": _parse_str_items(data.get("suggestions"), "suggestions"),
    }


async def generate_reflection(llm_call: Any, record: Dict[str, Any]) -> Dict[str, Any]:
    """调用 LLM 生成 AI 自省摘要；LLM 失败抛 RuntimeError，解析失败抛 ReflectionParseError。"""
    prompt = build_reflection_prompt(record)
    try:
        raw = await llm_call(prompt)
    except Exception as exc:  # noqa: BLE001 — LLM 调用失败统一转 RuntimeError
        raise RuntimeError(f"AI 自省摘要生成失败: {exc}") from exc
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeError("AI 自省摘要生成失败: LLM 空响应")
    try:
        return parse_reflection(raw)
    except ReflectionParseError as exc:
        raise ReflectionParseError(f"AI 自省摘要解析失败: {exc}") from exc


__all__ = [
    "MAX_REFLECTION_ITEMS",
    "MAX_REFLECTION_ITEM_CHARS",
    "MAX_TIMELINE_EVENTS",
    "ReflectionParseError",
    "SYSTEM_PROCESS_REFLECTION",
    "build_process_record",
    "build_reflection_prompt",
    "generate_reflection",
    "parse_reflection",
    "render_process_record_markdown",
]
