"""过程记录（process record）：构建 / Markdown / AI 自省 / 路由测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.research_pipeline.artifacts import ArtifactRecord, MemoryArtifactStore
from backend.research_pipeline.handoff import validate_stage_kind
from backend.research_pipeline.models import (
    CheckpointRecord,
    CheckpointStatus,
    PipelineStage,
    PipelineState,
    PipelineStatus,
)
from backend.research_pipeline.process_record import (
    MAX_FACTS_CHECKPOINTS,
    MAX_RECORD_ARTIFACTS,
    MAX_TIMELINE_EVENTS,
    PROMPT_FACTS_LIMIT,
    ReflectionParseError,
    build_process_record,
    build_reflection_prompt,
    generate_reflection,
    parse_reflection,
    render_process_record_markdown,
)
from backend.research_pipeline.router import (
    StateStore,
    create_research_pipeline_router,
)

pytestmark = pytest.mark.unit

BASE = "/api/v1/research-pipeline"


def _dt(day: int, hour: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)  # noqa: UP017


def _state() -> PipelineState:
    checkpoints = (
        CheckpointRecord(
            id="cp1",
            project_id="p1",
            stage=PipelineStage.IDEATION,
            status=CheckpointStatus.CONFIRMED,
            created_at=_dt(1, 8),
            confirmed_at=_dt(1, 9),
            user_decision="confirm",
            revision_round=0,
            note=None,
        ),
        CheckpointRecord(
            id="cp2",
            project_id="p1",
            stage=PipelineStage.LITERATURE,
            status=CheckpointStatus.SKIPPED,
            created_at=_dt(2, 8),
            confirmed_at=None,
            user_decision=None,
            revision_round=0,
            note="已有文献池",
        ),
        CheckpointRecord(
            id="cp3",
            project_id="p1",
            stage=PipelineStage.REVISION,
            status=CheckpointStatus.CONFIRMED,
            created_at=_dt(5, 8),
            confirmed_at=_dt(5, 9),
            user_decision="confirm",
            revision_round=1,
            note="按审稿意见修订",
        ),
        # 返工：同一阶段第二次 checkpoint（reopen 后重做）
        CheckpointRecord(
            id="cp4",
            project_id="p1",
            stage=PipelineStage.REVISION,
            status=CheckpointStatus.PENDING,
            created_at=_dt(6, 8),
            confirmed_at=None,
            user_decision=None,
            revision_round=1,
            note="重开修订",
        ),
    )
    return PipelineState(
        project_id="p1",
        current_stage=PipelineStage.FINALIZE,
        status=PipelineStatus.COMPLETED,
        revision_round=1,
        checkpoints=checkpoints,
        created_at=_dt(1, 7),
        updated_at=_dt(6, 9),
    )


def _artifacts():
    return [
        ArtifactRecord(
            id="a1",
            project_id="p1",
            stage="ideation",
            kind="rq_brief",
            path=None,
            sha256=None,
            metadata={"research_question": "Q"},
            created_at=_dt(1, 10).isoformat(),
        ),
        ArtifactRecord(
            id="a2",
            project_id="p1",
            stage="review",
            kind="review_report",
            path=None,
            sha256=None,
            metadata={"decision": "minor", "findings": 3, "roadmap": 2},
            created_at=_dt(4, 10).isoformat(),
        ),
        ArtifactRecord(
            id="a3",
            project_id="p1",
            stage="post_integrity",
            kind="integrity_report",
            path=None,
            sha256=None,
            metadata={"passed": True},
            created_at=_dt(5, 12).isoformat(),
        ),
        ArtifactRecord(
            id="a4",
            project_id="p1",
            stage="review",
            kind="review_report",
            path=None,
            sha256=None,
            metadata={"decision": "accept", "findings": 0, "roadmap": 0},
            created_at=_dt(6, 10).isoformat(),
        ),
    ]


def test_build_process_record_statistics_and_timeline():
    record = build_process_record(
        _state(), _artifacts(), generated_at=_dt(7, 0)
    )
    assert record["project_id"] == "p1"
    assert record["generated_at"] == _dt(7, 0).isoformat()
    assert record["pipeline"]["current_stage"] == "finalize"
    assert record["pipeline"]["status"] == "completed"
    assert record["pipeline"]["revision_round"] == 1
    assert record["reflection"] is None

    stats = record["statistics"]
    assert stats["stages_visited"] == 5
    assert stats["checkpoints_total"] == 4
    assert stats["checkpoints_confirmed"] == 2
    assert stats["checkpoints_skipped"] == 1
    assert stats["checkpoints_pending"] == 1
    assert stats["rework_checkpoints"] == 1
    assert stats["skips"] == [{"stage": "literature", "note": "已有文献池"}]
    assert stats["revision_round"] == 1
    assert stats["review_reports"] == 2
    assert stats["review_decisions"] == ["minor", "accept"]
    assert stats["integrity_reports"] == 1
    assert stats["artifact_counts"] == {
        "integrity_report": 1,
        "review_report": 2,
        "rq_brief": 1,
    }
    assert stats["artifacts_total"] == 4

    # 阶段按 PIPELINE_STAGE_ORDER 排序
    stage_names = [entry["stage"] for entry in record["stages"]]
    assert stage_names == [
        "ideation",
        "literature",
        "review",
        "revision",
        "post_integrity",
    ]
    revision_entry = next(
        entry for entry in record["stages"] if entry["stage"] == "revision"
    )
    assert len(revision_entry["checkpoints"]) == 2
    review_entry = next(
        entry for entry in record["stages"] if entry["stage"] == "review"
    )
    assert review_entry["artifact_count"] == 2

    # 时间线按时间升序
    times = [event["at"] for event in record["timeline"]]
    assert times == sorted(times)
    kinds = [event["kind"] for event in record["timeline"]]
    assert "checkpoint_created" in kinds
    assert "checkpoint_confirmed" in kinds
    assert "artifact" in kinds
    assert any(
        "登记产物 rq_brief" in event["summary"] for event in record["timeline"]
    )


def test_render_markdown_sections_and_reflection():
    record = build_process_record(_state(), _artifacts(), generated_at=_dt(7, 0))
    markdown = render_process_record_markdown(record)
    assert markdown.startswith("# 论文创建过程记录")
    assert "## 一、阶段过程日志" in markdown
    assert "| ideation | confirmed |" in markdown
    assert "## 二、修订与审稿轨迹" in markdown
    assert "跳过阶段：literature（已有文献池）" in markdown
    assert "审稿报告：2 份；决策序列：minor、accept" in markdown
    assert "返工 checkpoint 数：1" in markdown
    assert "## 三、产物链" in markdown
    assert "review/review_report" in markdown
    assert "## 四、时间线" in markdown
    assert "## 五、AI 自省摘要" in markdown
    assert "（尚未生成 AI 自省摘要）" in markdown

    record["reflection"] = {
        "behavior_summary": "整体流程平稳推进。",
        "what_ai_did_well": ["checkpoint 记录完整"],
        "what_ai_got_wrong": ["文献阶段被跳过"],
        "suggestions": ["下次补充完整性报告"],
    }
    with_reflection = render_process_record_markdown(record)
    assert "**行为概述**：整体流程平稳推进。" in with_reflection
    assert "- checkpoint 记录完整" in with_reflection
    assert "- 文献阶段被跳过" in with_reflection
    assert "- 下次补充完整性报告" in with_reflection
    assert "以上摘要由 AI 基于上方过程记录生成" in with_reflection


def test_parse_reflection_valid_fenced_and_limits():
    payload = {
        "behavior_summary": " 总体平稳 ",
        "what_ai_did_well": ["a", 3, " ", "b"],
        "what_ai_got_wrong": ["x" * 400],
        "suggestions": [str(i) for i in range(12)],
    }
    raw = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    parsed = parse_reflection(raw)
    assert parsed["behavior_summary"] == "总体平稳"
    assert parsed["what_ai_did_well"] == ["a", "b"]
    assert len(parsed["what_ai_got_wrong"][0]) == 300
    assert len(parsed["suggestions"]) == 8

    # 缺失列表按空列表处理
    parsed_min = parse_reflection(json.dumps({"behavior_summary": "ok"}))
    assert parsed_min["what_ai_did_well"] == []


def test_parse_reflection_rejects_invalid():
    with pytest.raises(ReflectionParseError, match="解析失败"):
        parse_reflection("not json")
    with pytest.raises(ReflectionParseError, match="对象"):
        parse_reflection(json.dumps(["a"]))
    with pytest.raises(ReflectionParseError, match="behavior_summary"):
        parse_reflection(json.dumps({"behavior_summary": "  "}))
    with pytest.raises(ReflectionParseError, match="字符串数组"):
        parse_reflection(
            json.dumps({"behavior_summary": "ok", "suggestions": "not-list"})
        )


def test_generate_reflection_with_fake_llm():
    record = build_process_record(_state(), _artifacts(), generated_at=_dt(7, 0))
    seen = []

    async def llm(prompt: str) -> str:
        seen.append(prompt)
        return json.dumps(
            {
                "behavior_summary": "流程平稳。",
                "what_ai_did_well": ["完整记录"],
                "what_ai_got_wrong": [],
                "suggestions": ["保持"],
            },
            ensure_ascii=False,
        )

    reflection = asyncio.run(generate_reflection(llm, record))
    assert reflection["behavior_summary"] == "流程平稳。"
    assert len(seen) == 1
    assert "事实摘要" in seen[0]
    assert "literature" in seen[0]

    async def boom(prompt: str) -> str:
        raise RuntimeError("llm down")

    with pytest.raises(RuntimeError, match="生成失败"):
        asyncio.run(generate_reflection(boom, record))

    async def empty(prompt: str) -> str:
        return "  "

    with pytest.raises(RuntimeError, match="空响应"):
        asyncio.run(generate_reflection(empty, record))

    async def bad(prompt: str) -> str:
        return "not json"

    with pytest.raises(ReflectionParseError, match="解析失败"):
        asyncio.run(generate_reflection(bad, record))


def _client(store, artifact_store, llm_provider=None):
    app = FastAPI()
    app.include_router(
        create_research_pipeline_router(
            llm_provider=llm_provider,
            store=store,
            artifact_store=artifact_store,
        )
    )
    return TestClient(app)


def _seeded():
    store = StateStore()
    asyncio.run(store.save(_state()))
    artifact_store = MemoryArtifactStore()
    for item in _artifacts():
        asyncio.run(
            artifact_store.record(
                item.project_id,
                item.stage,
                item.kind,
                path=item.path,
                sha256=item.sha256,
                metadata=item.metadata,
            )
        )
    return store, artifact_store


def test_process_record_get_and_post_without_llm():
    store, artifact_store = _seeded()
    client = _client(store, artifact_store)
    resp = client.get(f"{BASE}/p1/process-record")
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reflection"] is None
    # 产物仓储按最新在前返回，但记录内决策序列必须按时间升序（minor → accept）
    assert data["statistics"]["review_decisions"] == ["minor", "accept"]
    assert "## 五、AI 自省摘要" in data["markdown"]
    assert "（尚未生成 AI 自省摘要）" in data["markdown"]

    resp = client.post(
        f"{BASE}/p1/process-record", json={"with_reflection": False}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["reflection"] is None

    # 默认 with_reflection=True 且无 LLM → 503
    resp = client.post(f"{BASE}/p1/process-record", json={})
    assert resp.status_code == 503


def test_process_record_unknown_project_returns_404():
    client = _client(StateStore(), MemoryArtifactStore())
    assert client.get(f"{BASE}/nope/process-record").status_code == 404
    assert (
        client.post(f"{BASE}/nope/process-record", json={}).status_code == 404
    )


def test_process_record_post_with_reflection():
    store, artifact_store = _seeded()
    calls = []

    async def llm(prompt: str) -> str:
        calls.append(prompt)
        return json.dumps(
            {
                "behavior_summary": "按流程推进。",
                "what_ai_did_well": ["留痕完整"],
                "what_ai_got_wrong": ["跳过文献阶段"],
                "suggestions": ["补充说明"],
            },
            ensure_ascii=False,
        )

    client = _client(store, artifact_store, llm_provider=lambda: llm)
    resp = client.post(f"{BASE}/p1/process-record", json={})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reflection"]["behavior_summary"] == "按流程推进。"
    assert data["reflection"]["what_ai_got_wrong"] == ["跳过文献阶段"]
    assert "**行为概述**：按流程推进。" in data["markdown"]
    assert len(calls) == 1

    # LLM 返回非法 JSON → 422
    async def bad_llm(prompt: str) -> str:
        return "not json"

    client_bad = _client(store, artifact_store, llm_provider=lambda: bad_llm)
    resp = client_bad.post(f"{BASE}/p1/process-record", json={})
    assert resp.status_code == 422

    # LLM 调用异常 → 502
    async def boom_llm(prompt: str) -> str:
        raise RuntimeError("upstream down")

    client_boom = _client(store, artifact_store, llm_provider=lambda: boom_llm)
    resp = client_boom.post(f"{BASE}/p1/process-record", json={})
    assert resp.status_code == 502
    assert "AI 自省摘要生成失败" in resp.json()["detail"]


def test_build_process_record_sorts_artifacts_chronologically():
    # 产物仓储按最新在前返回：传入倒序列表仍按时间升序整理产物与决策序列
    artifacts_desc = list(reversed(_artifacts()))
    record = build_process_record(_state(), artifacts_desc, generated_at=_dt(7, 0))
    assert record["statistics"]["review_decisions"] == ["minor", "accept"]
    created = [item["created_at"] for item in record["artifacts"]]
    assert created == sorted(created)
    assert record["artifacts"][0]["kind"] == "rq_brief"
    assert record["artifacts"][-1]["kind"] == "review_report"


def test_build_process_record_caps_artifacts_list():
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)  # noqa: UP017
    artifacts = [
        ArtifactRecord(
            id=f"a{i}",
            project_id="p1",
            stage="writing",
            kind="draft",
            path=None,
            sha256=None,
            metadata={},
            created_at=(base + timedelta(minutes=i)).isoformat(),
        )
        for i in range(205)
    ]
    record = build_process_record(_state(), artifacts, generated_at=_dt(7, 0))
    assert record["statistics"]["artifacts_total"] == 205
    assert len(record["artifacts"]) == MAX_RECORD_ARTIFACTS
    assert record["artifacts"][0]["created_at"] == (
        base + timedelta(minutes=5)
    ).isoformat()
    markdown = render_process_record_markdown(record)
    assert "仅列出最近 200 条，共 205 条" in markdown


def test_build_process_record_truncates_timeline_head_and_tail():
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)  # noqa: UP017
    checkpoints = tuple(
        CheckpointRecord(
            id=f"c{i}",
            project_id="p1",
            stage=PipelineStage.WRITING,
            status=CheckpointStatus.CONFIRMED,
            created_at=base + timedelta(minutes=i),
            confirmed_at=base + timedelta(minutes=i, seconds=30),
            user_decision="confirm",
            revision_round=0,
            note=None,
        )
        for i in range(120)
    )
    state = PipelineState(
        project_id="p1",
        current_stage=PipelineStage.FINALIZE,
        status=PipelineStatus.COMPLETED,
        revision_round=0,
        checkpoints=checkpoints,
        created_at=base,
        updated_at=base,
    )
    record = build_process_record(state, [], generated_at=_dt(7, 0))
    assert len(record["timeline"]) == MAX_TIMELINE_EVENTS
    truncated = [event for event in record["timeline"] if event["kind"] == "truncated"]
    assert len(truncated) == 1
    assert "省略中间" in truncated[0]["summary"]
    # 头部保留最早事件、尾部保留最近事件
    assert record["timeline"][0]["at"] == base.isoformat()
    assert record["timeline"][-1]["at"] == (
        base + timedelta(minutes=119, seconds=30)
    ).isoformat()


def test_reflection_prompt_stays_valid_json_within_budget():
    base = datetime(2026, 12, 1, tzinfo=timezone.utc)  # noqa: UP017
    checkpoints = tuple(
        CheckpointRecord(
            id=f"c{i}",
            project_id="p1",
            stage=PipelineStage.WRITING,
            status=CheckpointStatus.CONFIRMED,
            created_at=base + timedelta(minutes=i),
            confirmed_at=base + timedelta(minutes=i),
            user_decision="confirm",
            revision_round=0,
            note="长备注" * 100,
        )
        for i in range(120)
    )
    state = PipelineState(
        project_id="p1",
        current_stage=PipelineStage.FINALIZE,
        status=PipelineStatus.COMPLETED,
        revision_round=0,
        checkpoints=checkpoints,
        created_at=base,
        updated_at=base,
    )
    record = build_process_record(state, _artifacts() * 20, generated_at=_dt(7, 0))
    prompt = build_reflection_prompt(record)
    marker = "事实摘要（JSON）：\n"
    assert marker in prompt
    facts_text = prompt.split(marker, 1)[1]
    assert len(facts_text) <= PROMPT_FACTS_LIMIT
    facts = json.loads(facts_text)  # 裁剪后仍是合法 JSON
    assert facts["truncated"] is True
    assert len(facts["checkpoints"]) <= MAX_FACTS_CHECKPOINTS


def test_markdown_inline_collapses_newlines_in_notes():
    checkpoints = (
        CheckpointRecord(
            id="c1",
            project_id="p1",
            stage=PipelineStage.LITERATURE,
            status=CheckpointStatus.SKIPPED,
            created_at=_dt(1, 8),
            confirmed_at=None,
            user_decision=None,
            revision_round=0,
            note="已有\n文献池",
        ),
    )
    state = PipelineState(
        project_id="p1",
        current_stage=PipelineStage.PLANNING,
        status=PipelineStatus.ACTIVE,
        revision_round=0,
        checkpoints=checkpoints,
        created_at=_dt(1, 7),
        updated_at=_dt(1, 9),
    )
    markdown = render_process_record_markdown(
        build_process_record(state, [], generated_at=_dt(2, 0))
    )
    assert "跳过阶段：literature（已有 文献池）" in markdown
    assert "已有\n文献池" not in markdown


def test_process_record_post_without_body_defaults_to_reflection():
    store, artifact_store = _seeded()

    async def llm(prompt: str) -> str:
        return json.dumps({"behavior_summary": "ok"}, ensure_ascii=False)

    client = _client(store, artifact_store, llm_provider=lambda: llm)
    resp = client.post(f"{BASE}/p1/process-record")
    assert resp.status_code == 200, resp.text
    assert resp.json()["reflection"]["behavior_summary"] == "ok"


def test_handoff_allows_process_record_under_finalize():
    assert validate_stage_kind("finalize", "process_record").value == "finalize"
    assert validate_stage_kind("finalize", "export").value == "finalize"
    with pytest.raises(ValueError, match="不允许产物"):
        validate_stage_kind("ideation", "process_record")


def test_failure_mode_audit_aggregates_latest_per_stage():
    artifacts = [
        ArtifactRecord(
            id="i1",
            project_id="p1",
            stage="pre_integrity",
            kind="integrity_report",
            path=None,
            sha256=None,
            metadata={
                "report_id": "r1",
                "stage": "pre_integrity",
                "strict": False,
                "passed": False,
                "results": [
                    {"mode": "M1", "verdict": "suspected"},
                    {"mode": "M2", "verdict": "pass"},
                ],
                "overrides": [],
                "failure_modes": [],
                "pending_modes": ["M1"],
            },
            created_at=_dt(3, 10).isoformat(),
        ),
        ArtifactRecord(
            id="i2",
            project_id="p1",
            stage="pre_integrity",
            kind="integrity_report",
            path=None,
            sha256=None,
            metadata={
                "report_id": "r1",
                "stage": "pre_integrity",
                "strict": False,
                "passed": True,
                "results": [
                    {"mode": "M1", "verdict": "suspected"},
                    {"mode": "M2", "verdict": "pass"},
                ],
                "overrides": [
                    {
                        "mode": "M1",
                        "action": "override_with_reason",
                        "reason": "已人工复核",
                        "decided_at": _dt(3, 11).isoformat(),
                    }
                ],
                "failure_modes": [],
                "pending_modes": [],
            },
            created_at=_dt(3, 11).isoformat(),
        ),
        ArtifactRecord(
            id="i3",
            project_id="p1",
            stage="post_integrity",
            kind="integrity_report",
            path=None,
            sha256=None,
            metadata={
                "report_id": "r2",
                "stage": "post_integrity",
                "strict": True,
                "passed": True,
                "results": [{"mode": "M2", "verdict": "pass"}],
                "overrides": [],
                "failure_modes": [],
                "pending_modes": [],
            },
            created_at=_dt(5, 12).isoformat(),
        ),
    ]
    record = build_process_record(_state(), artifacts, generated_at=_dt(7, 0))
    stages = record["failure_mode_audit"]["stages"]
    assert [entry["stage"] for entry in stages] == [
        "pre_integrity",
        "post_integrity",
    ]
    pre = stages[0]
    assert pre["passed"] is True  # 最新一份（含 override 留档）生效
    assert pre["overrides"][0]["reason"] == "已人工复核"
    assert pre["pending_modes"] == []
    assert pre["verdicts"] == {"M1": "suspected", "M2": "pass"}
    assert stages[1]["strict"] is True

    markdown = render_process_record_markdown(record)
    assert "## 六、失败模式审计日志（Failure Mode Audit Log）" in markdown
    assert "pre_integrity" in markdown
    assert "人工裁定 M1 · override_with_reason · 理由：已人工复核" in markdown


def test_failure_mode_audit_empty_when_no_integrity_artifacts():
    record = build_process_record(_state(), [], generated_at=_dt(7, 0))
    assert record["failure_mode_audit"]["stages"] == []
    markdown = render_process_record_markdown(record)
    assert "（尚无完整性检查审计记录）" in markdown


def test_statistics_include_budget_and_trust_fields():
    from dataclasses import replace as _replace

    state = _replace(_state(), max_revision_rounds=4, auto_advance=True)
    record = build_process_record(state, _artifacts(), generated_at=_dt(7, 0))
    stats = record["statistics"]
    assert stats["max_revision_rounds"] == 4
    assert stats["auto_advance"] is True
