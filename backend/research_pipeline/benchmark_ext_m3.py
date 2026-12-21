# ruff: noqa: UP006, UP007, UP035, UP045
"""benchmark 评估器扩展 M3（P2 批次九类新门禁）。

从 ``benchmark_ext.py`` 拆出（架构棘轮：文件贴近 800 行上限）：
literature_kernel / literature_auto / source_pool / measurement /
citation_metrics / sxs_eval / perspective_queries / figure_trace /
presentation_qa。只调用各模块既有纯函数（不复制逻辑）。
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from pathlib import Path
from typing import Any, Dict

from backend.literature.perspective import (
    compress_dialogue_history,
    count_words,
    parse_personas,
    unused_evidence_questions,
)
from backend.literature.pipeline.auto_runner import run_auto
from backend.literature.pipeline.invalidation import detect_stale_stages
from backend.literature.pipeline.navigator import next_step as lit_next_step
from backend.literature.pipeline.transactions import (
    prepare as lit_prepare,
    record as lit_record,
)
from backend.literature.run_lock import (
    LOCK_FILENAME,
    RunLockBusy,
    acquire_run_lock,
)
from backend.literature.run_store import (
    create_run as create_literature_run,
    write_json as write_run_json,
)
from backend.research_pipeline.figure_trace import (
    cross_check_manuscript,
    parse_figure_table_trace,
    validate_trace_entries,
)
from backend.research_pipeline.measurement import (
    build_envelope,
    not_run_envelope,
    validate_envelope,
)
from backend.research_pipeline.outline_hint import outline_hint_from_planning_items
from backend.research_pipeline.source_pool import (
    merge_pools,
    pool_from_literature_papers,
    pool_from_orch_facts,
    pool_from_passport_papers,
)
from backend.research_pipeline.stage_bridge import (
    bridge_report,
    pipeline_stage_to_phase,
    project_phase_for_completed,
)
from backend.research_pipeline.sxs_eval import (
    aggregate_sxs,
    parse_sxs_verdict,
    run_sxs_pair,
)
from backend.research_writing.citation_metrics import (
    citation_f1,
    citation_f1_from_text,
)
from backend.research_writing.presentation_qa import (
    classify_fill_ratio,
    evaluate_text_frame,
)


def _bench_stale_lock_payload(epoch: float = 1000.0) -> Dict[str, Any]:
    return {
        "pid": 111,
        "owner": "pid-111",
        "token": "old",
        "acquired_at": "2026-01-01T00:00:00+00:00",
        "heartbeat_at": "2026-01-01T00:00:00+00:00",
        "heartbeat_epoch": float(epoch),
    }


def _bench_paper(key: str) -> Dict[str, Any]:
    return {
        "paper_key": key,
        "title": f"Title {key}",
        "authors": ["A"],
        "year": "2024",
        "venue": "V",
        "doi": "",
        "url": "",
    }


def _bench_search_artifacts() -> Dict[str, Any]:
    return {
        "query_log.jsonl": [{"query": "q", "site_id": "s", "result_count": 1}],
        "papers.jsonl": [_bench_paper("p1"), _bench_paper("p2")],
    }


def _case_int(case: Dict[str, Any], key: str, default: int) -> int:
    """读整数参数：缺省（None）才回落 default，显式 0 不被吞。"""
    value = case.get(key)
    return int(default if value is None else value)


def eval_literature_kernel(case: Dict[str, Any]) -> Dict[str, Any]:
    """文献内核（M3-1）：run.lock 忙拒/过期接管 + 失效传播检测。"""
    op = str(case.get("op") or "")
    with tempfile.TemporaryDirectory() as tmp:
        rd = Path(tmp) / "lockdir"
        rd.mkdir()
        if op == "lock_busy":
            busy = False
            with acquire_run_lock(rd, pid=1, now=1000.0, token="t1"):
                try:
                    with acquire_run_lock(rd, pid=2, now=1100.0, token="t2"):
                        pass
                except RunLockBusy:
                    busy = True
            return {
                "busy": busy,
                "released": not (rd / LOCK_FILENAME).exists(),
            }
        if op == "lock_takeover":
            write_run_json(
                rd / LOCK_FILENAME,
                _bench_stale_lock_payload(float(case.get("epoch", 1000.0))),
            )
            with acquire_run_lock(
                rd,
                pid=2,
                now=float(case.get("now", 1400.0)),
                stale_after=300,
                token="new",
            ) as lock:
                held = json.loads(
                    (rd / LOCK_FILENAME).read_text(encoding="utf-8")
                )
                takeovers = lock.takeovers
                held_token = held.get("token")
            return {
                "takeovers": takeovers,
                "held_token": held_token,
                "released": not (rd / LOCK_FILENAME).exists(),
            }
        if op == "invalidation":
            run = create_literature_run(Path(tmp), topic="bench", site_id="s")
            rdir = Path(run.run_dir)
            write_run_json(rdir / "scope.json", {"answer": "聚焦 X"})
            request = lit_prepare(rdir, "search")
            lit_record(
                rdir,
                "search",
                {
                    "request_id": request.request_id,
                    "artifacts": _bench_search_artifacts(),
                },
            )
            mutate = str(case.get("mutate") or "input")
            if mutate == "input":
                write_run_json(rdir / "scope.json", {"answer": "聚焦 Y"})
            elif mutate == "input_then_prepare":
                # 改输入后重新 prepare（新 request_id）但未 record →
                # 必须仍判 stale（request_superseded），不能被 prepare 洗白。
                write_run_json(rdir / "scope.json", {"answer": "聚焦 Y"})
                lit_prepare(rdir, "search")
            elif mutate == "output":
                papers = rdir / "papers.jsonl"
                papers.write_text(
                    papers.read_text(encoding="utf-8")
                    + '{"paper_key":"p3"}\n',
                    encoding="utf-8",
                )
            elif mutate == "delete":
                (rdir / "query_log.jsonl").unlink()
            stale = detect_stale_stages(rdir)
            step = lit_next_step(rdir)
            return {
                "stale": [[item.stage, item.kind] for item in stale],
                "next_stage": step.stage,
                "needs_work": [finding.code for finding in step.needs_work],
            }
    return {"error": "unknown_op"}


def eval_literature_auto(case: Dict[str, Any]) -> Dict[str, Any]:
    """文献内核（M3-2）：next_step 驱动的 LLM/命令步骤自动执行（fake LLM）。"""
    with tempfile.TemporaryDirectory() as tmp:
        run = create_literature_run(Path(tmp), topic="bench", site_id="s")
        rdir = Path(run.run_dir)
        if case.get("setup") == "command_assemble":
            write_run_json(rdir / "scope.json", {"answer": "聚焦 X"})
            request = lit_prepare(rdir, "search")
            lit_record(
                rdir,
                "search",
                {
                    "request_id": request.request_id,
                    "artifacts": _bench_search_artifacts(),
                },
            )
            (rdir / "evidence.jsonl").write_text(
                "\n".join(
                    [
                        '{"evidence_id": "ev-1", "paper_key": "p1", "kind": "finding", "text": "a"}',
                        '{"evidence_id": "ev-2", "paper_key": "p2", "kind": "finding", "text": "b"}',
                        '{"evidence_id": "ev-3", "paper_key": "p1", "kind": "quote", "text": "c"}',
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            write_run_json(
                rdir / "outline.json",
                {
                    "title": "T",
                    "sections": [
                        {
                            "id": "intro",
                            "title": "引言",
                            "summary": "s",
                            "source_keys": ["p1"],
                        }
                    ],
                },
            )
            (rdir / "draft_sections").mkdir(parents=True, exist_ok=True)
            (rdir / "draft_sections" / "intro.md").write_text(
                "## 引言\n\n正文 [cite:p1]", encoding="utf-8"
            )
        elif case.get("scope"):
            write_run_json(rdir / "scope.json", {"answer": case["scope"]})

        outputs = list(case.get("llm_outputs") or [])
        cursor = {"i": 0}

        async def fake_llm(messages):
            index = cursor["i"]
            cursor["i"] += 1
            spec = outputs[index] if index < len(outputs) else "not json"
            if isinstance(spec, str):
                return spec
            match = re.search(r"request_id: (lit-[^\s]+)", messages[0]["content"])
            rid = match.group(1) if match else ""
            return json.dumps(
                {
                    "request_id": spec.get("request_id") or rid,
                    "artifacts": spec.get("artifacts") or {},
                }
            )

        result = asyncio.run(
            run_auto(rdir, fake_llm, max_steps=_case_int(case, "max_steps", 1))
        )
        return {
            "codes": [row["code"] for row in result["steps"]],
            "kinds": [row["kind"] for row in result["steps"]],
            "stopped_reason": result["stopped_reason"],
            "next_stage": result["next"].get("stage"),
            "llm_calls": cursor["i"],
        }


def eval_source_pool(case: Dict[str, Any]) -> Dict[str, Any]:
    """池统一协议 + 阶段桥接 + 规划大纲 hint（M3-3）。"""
    out: Dict[str, Any] = {}
    if "literature" in case or "passport" in case or "facts" in case:
        liter = pool_from_literature_papers(case.get("literature") or [])
        passport = pool_from_passport_papers(case.get("passport") or [])
        facts = pool_from_orch_facts(case.get("facts") or [])
        merged = merge_pools(liter, passport, facts)
        out["paper_keys"] = [paper.key for paper in merged["papers"]]
        out["aliases"] = [list(paper.aliases) for paper in merged["papers"]]
        out["fact_count"] = len(merged["facts"])
        out["duplicate_reasons"] = [
            row["reason"] for row in merged["duplicates"]
        ]
    if "stage" in case:
        out["mapped_phase"] = pipeline_stage_to_phase(case.get("stage"))
    if "project_phase" in case and "stage" in case:
        out["aligned"] = bridge_report(
            case.get("project_phase"), case.get("stage")
        )["aligned"]
    if "completed_stages" in case:
        out["current_phase"] = project_phase_for_completed(
            case.get("completed_stages") or []
        )
    if "outline_items" in case:
        hint = outline_hint_from_planning_items(case.get("outline_items"))
        sections = (hint or {}).get("sections") or []
        out["hint_titles"] = [section["title"] for section in sections]
        out["hint_ids"] = [section["id"] for section in sections]
    return out


def eval_measurement(case: Dict[str, Any]) -> Dict[str, Any]:
    """held-out 测量信封（M3-4）：构建/校验/NOT_RUN/篡改。"""
    op = str(case.get("op") or "build")
    if op == "not_run":
        env = not_run_envelope(
            str(case.get("experiment_id") or "exp"),
            str(case.get("reason") or "not_run"),
            rubric_text=str(case.get("rubric") or ""),
        )
        return {
            "status": env["status"],
            "valid": validate_envelope(env)["valid"],
            "reason": env["reason"],
        }
    env = build_envelope(
        str(case.get("experiment_id") or "exp"),
        str(case.get("rubric") or ""),
        case.get("judge_results") or [],
    )
    if op == "tamper":
        env = dict(env, agreement=case.get("override_agreement"))
    verdict = validate_envelope(env)
    return {
        "status": env["status"],
        "families": env["judge_families"],
        "replicates": env["replicates"],
        "agreement": env["agreement"],
        "valid": verdict["valid"],
        "errors": verdict["errors"],
        "reason": env.get("reason", ""),
    }


def eval_citation_metrics(case: Dict[str, Any]) -> Dict[str, Any]:
    """citation F1（M3-4）：precision/recall/F1 + P0 必引。"""
    if "draft" in case:
        result = citation_f1_from_text(
            str(case.get("draft") or ""),
            case.get("gold") or [],
            case.get("p0") or [],
        )
    else:
        result = citation_f1(
            case.get("cited") or [],
            case.get("gold") or [],
            case.get("p0") or [],
        )
    return {
        key: result[key]
        for key in ("precision", "recall", "f1", "missing_p0", "p0_recall")
    }


def eval_sxs_eval(case: Dict[str, Any]) -> Dict[str, Any]:
    """SxS 成对评测（M3-4）：解析/聚合/正反两序。"""
    op = str(case.get("op") or "aggregate")
    if op == "parse":
        parsed = parse_sxs_verdict(str(case.get("raw") or ""))
        return {
            "winner": parsed["winner"],
            "has_error": bool(parsed["error"]),
        }
    if op == "run":
        judge_output = str(
            case.get("judge_output") or '{"winner": "A", "reason": "x"}'
        )

        async def fake_judge(messages):
            return judge_output

        result = asyncio.run(
            run_sxs_pair("left draft", "right draft", fake_judge, rubric="r")
        )
        return {
            "winner": result["winner"],
            "position_bias": result["position_bias"],
            "consistent": result["consistent"],
        }
    agg = aggregate_sxs(
        str(case.get("first") or ""), str(case.get("second") or "")
    )
    return {
        "winner": agg["winner"],
        "position_bias": agg["position_bias"],
        "consistent": agg["consistent"],
    }


def eval_perspective_queries(case: Dict[str, Any]) -> Dict[str, Any]:
    """STORM 视角提问（M3-5）：persona 解析 / 历史压缩 / 未用证据出题。"""
    op = str(case.get("op") or "")
    if op == "personas":
        return {
            "personas": list(
                parse_personas(
                    str(case.get("raw") or ""),
                    _case_int(case, "max_personas", 3),
                )
            )
        }
    if op == "compress":
        text = compress_dialogue_history(
            case.get("turns") or [],
            recent=_case_int(case, "recent", 4),
            max_words=_case_int(case, "max_words", 2500),
        )
        return {
            "words": count_words(text),
            "has_omit": "Omit the answer" in text,
            "contains": [
                str(tok)
                for tok in (case.get("expect_contains") or [])
                if str(tok) in text
            ],
            "absent": [
                str(tok)
                for tok in (case.get("expect_absent") or [])
                if str(tok) not in text
            ],
        }
    if op == "unused":
        rows = unused_evidence_questions(
            case.get("used") or [],
            case.get("results") or [],
            focus=str(case.get("focus") or ""),
            limit=_case_int(case, "limit", 3),
        )
        return {"urls": [row["url"] for row in rows]}
    return {"error": "unknown_op"}


def eval_figure_trace(case: Dict[str, Any]) -> Dict[str, Any]:
    """图表 trace（M3-6）：解析 / 条目校验 / 稿件双向核对。"""
    op = str(case.get("op") or "validate")
    entries = (
        parse_figure_table_trace(case.get("raw"))
        if "raw" in case
        else (case.get("entries") or [])
    )
    if op == "parse":
        return {"count": len(entries)}
    if op == "cross_check":
        result = cross_check_manuscript(
            entries, str(case.get("draft") or "")
        )
        return {
            "ok": result["ok"],
            "blocking": result["blocking"],
            "advisory": result["advisory"],
            "codes": sorted({row["code"] for row in result["findings"]}),
        }
    findings = validate_trace_entries(entries)
    return {
        "codes": [row["code"] for row in findings],
        "severities": [row["severity"] for row in findings],
    }


def eval_presentation_qa(case: Dict[str, Any]) -> Dict[str, Any]:
    """演示实测 QA（M3-6）：fullRatio 五档 + 文本框估算。"""
    op = str(case.get("op") or "classify")
    if op == "estimate":
        paragraphs = [
            (str(item[0]), item[1])
            for item in (case.get("paragraphs") or [])
            if isinstance(item, (list, tuple)) and len(item) >= 2  # noqa: UP038
        ]
        evaluated = evaluate_text_frame(
            paragraphs,
            float(case.get("width") or 400.0),
            float(case.get("height") or 100.0),
            float(case.get("default_font") or 18.0),
        )
        return {
            "band": evaluated["band"],
            "font_pt": evaluated["font_pt"],
        }
    return {"band": classify_fill_ratio(case.get("ratio"))}


__all__ = [
    "eval_citation_metrics",
    "eval_figure_trace",
    "eval_literature_auto",
    "eval_literature_kernel",
    "eval_measurement",
    "eval_perspective_queries",
    "eval_presentation_qa",
    "eval_source_pool",
    "eval_sxs_eval",
]
