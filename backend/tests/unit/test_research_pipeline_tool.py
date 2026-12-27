# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具的行为测试。

覆盖：未初始化 status、幂等 init、confirm→advance 正常路径、未确认不可推进、
MANDATORY 阶段不可跳过、REVIEW 决策推断、产物登记白名单、project_id 缺省解析。
"""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace

from backend.data.database import Database
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.research_pipeline.artifacts import PipelineArtifactRepository
from backend.tools.research_pipeline_tool import ResearchPipelineTool


def _tool(tmp_path: Path, project_id: str = "proj-1") -> ResearchPipelineTool:
    db = Database(str(tmp_path / "test.db"))
    return ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: project_id,
    )


def _current_checkpoint(tool: ResearchPipelineTool) -> dict:
    result = tool.execute(action="status")
    assert result.success, result.error
    return result.content["current_checkpoint"]


def _confirm_and_advance(tool: ResearchPipelineTool, **advance_kwargs) -> None:
    cp = _current_checkpoint(tool)
    confirmed = tool.execute(action="confirm", checkpoint_id=cp["id"], decision="ok")
    assert confirmed.success, confirmed.error
    advanced = tool.execute(action="advance", **advance_kwargs)
    assert advanced.success, advanced.error


def test_risk_is_write_local() -> None:
    assert ResearchPipelineTool.risk == RiskClass.WRITE_LOCAL


def test_status_before_init(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="status")
    assert result.success
    assert result.content["initialized"] is False


def test_init_is_idempotent(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    first = tool.execute(action="init")
    assert first.success, first.error
    assert first.content["created"] is True
    assert first.content["state"]["current_stage"] == "ideation"

    second = tool.execute(action="init")
    assert second.success, second.error
    assert second.content["created"] is False


def test_confirm_and_advance(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success

    _confirm_and_advance(tool)

    state = tool.execute(action="status").content["state"]
    assert state["current_stage"] == "literature"
    assert state["checkpoints"][-1]["status"] == "pending"


def test_advance_requires_confirmed_checkpoint(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="advance")
    assert not result.success
    assert "尚未确认" in (result.error or "")


def test_skip_mandatory_stage_rejected(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    # ideation → literature → planning → writing → pre_integrity
    for _ in range(4):
        _confirm_and_advance(tool)
    assert (
        tool.execute(action="status").content["state"]["current_stage"]
        == "pre_integrity"
    )
    cp = _current_checkpoint(tool)
    result = tool.execute(action="skip", checkpoint_id=cp["id"], reason="赶时间")
    assert not result.success
    assert "强制确认阶段" in (result.error or "")


def test_skip_requires_reason(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    cp = _current_checkpoint(tool)
    result = tool.execute(action="skip", checkpoint_id=cp["id"], reason="  ")
    assert not result.success
    assert "理由" in (result.error or "")


def test_advance_review_uses_decision(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    for _ in range(4):  # → pre_integrity
        _confirm_and_advance(tool)
    _confirm_and_advance(tool, integrity_passed=True)  # pre_integrity → review
    assert (
        tool.execute(action="status").content["state"]["current_stage"] == "review"
    )
    _confirm_and_advance(tool, decision="accept")  # review → finalize
    assert (
        tool.execute(action="status").content["state"]["current_stage"] == "finalize"
    )


def test_record_artifact_and_list(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    recorded = tool.execute(
        action="record_artifact", stage="ideation", kind="rq_brief", path="brief.json"
    )
    assert recorded.success, recorded.error
    assert recorded.content["artifact"]["kind"] == "rq_brief"

    listed = tool.execute(action="artifacts", stage="ideation")
    assert listed.success, listed.error
    assert [a["kind"] for a in listed.content["artifacts"]] == ["rq_brief"]


def test_record_artifact_rejects_wrong_kind(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="record_artifact", stage="ideation", kind="passport")
    assert not result.success
    assert "不允许" in (result.error or "")


def test_record_artifact_requires_init(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    result = tool.execute(
        action="record_artifact", stage="ideation", kind="rq_brief", path="brief.json"
    )
    assert not result.success
    assert "not_initialized" in (result.error or "")


def test_missing_project_id(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    tool = ResearchPipelineTool(
        policy=ToolPolicy(),
        db_getter=lambda: db,
        project_id_getter=lambda: None,
    )
    result = tool.execute(action="status")
    assert not result.success
    assert "project_id" in (result.error or "")


def test_explicit_project_must_match_session(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    tool = ResearchPipelineTool(
        policy=ToolPolicy(),
        db_getter=lambda: db,
        project_id_getter=lambda: "bound-proj",
    )
    result = tool.execute(action="status", project_id="other-proj")
    assert not result.success
    assert "project_scope_violation" in (result.error or "")


def test_advance_falls_back_to_confirmed_decision(tmp_path: Path) -> None:
    """UI 真实流程：REVIEW 阶段 confirm 时记下 decision，advance 不再重复传。"""
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    for _ in range(4):  # → pre_integrity
        _confirm_and_advance(tool)
    _confirm_and_advance(tool, integrity_passed=True)  # pre_integrity → review
    cp = _current_checkpoint(tool)
    confirmed = tool.execute(
        action="confirm", checkpoint_id=cp["id"], decision="accept"
    )
    assert confirmed.success, confirmed.error
    advanced = tool.execute(action="advance")  # 不传 decision，回落 checkpoint 记录
    assert advanced.success, advanced.error
    assert advanced.content["state"]["current_stage"] == "finalize"


def test_advance_rejects_non_bool_integrity(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    _confirm_and_advance(tool)  # → literature
    cp = _current_checkpoint(tool)
    assert tool.execute(action="confirm", checkpoint_id=cp["id"]).success
    result = tool.execute(action="advance", integrity_passed="false")
    assert not result.success
    assert "布尔值" in (result.error or "")


def test_advance_accepts_explicit_target_stage(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    for _ in range(4):  # → pre_integrity
        _confirm_and_advance(tool)
    cp = _current_checkpoint(tool)
    assert tool.execute(action="confirm", checkpoint_id=cp["id"]).success
    result = tool.execute(action="advance", target_stage="review")
    assert result.success, result.error
    assert result.content["state"]["current_stage"] == "review"


def test_artifacts_requires_init(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="artifacts")
    assert not result.success
    assert "not_initialized" in (result.error or "")


def test_unknown_action_and_invalid_stage(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert not tool.execute(action="nope").success
    result = tool.execute(action="init", start_stage="nope")
    assert not result.success
    assert "invalid_argument" in (result.error or "")


def test_concurrent_confirm_has_single_winner(tmp_path: Path) -> None:
    """并发 confirm 同一 checkpoint：恰有一个成功（事务内 read-modify-write）。"""
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    cp = _current_checkpoint(tool)
    barrier = threading.Barrier(2)
    results = []

    def worker() -> None:
        barrier.wait()
        results.append(tool.execute(action="confirm", checkpoint_id=cp["id"]))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(1 for result in results if result.success) == 1
    errors = [result.error or "" for result in results if not result.success]
    assert any("不可确认" in error for error in errors)


def test_reopen_and_reset_actions(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    _confirm_and_advance(tool, target_stage="literature")
    _confirm_and_advance(tool, target_stage="planning")

    reopened = tool.execute(
        action="reopen", target_stage="literature", reason="补文献"
    )
    assert reopened.success, reopened.error
    state = tool.execute(action="status").content["state"]
    assert state["current_stage"] == "literature"
    assert state["checkpoints"][-1]["status"] == "pending"
    assert state["checkpoints"][-1]["note"] == "补文献"

    forward = tool.execute(action="reopen", target_stage="finalize")
    assert not forward.success
    assert "invalid_transition" in (forward.error or "")

    missing_target = tool.execute(action="reopen")
    assert not missing_target.success
    assert "invalid_argument" in (missing_target.error or "")

    reset = tool.execute(action="reset", start_stage="review")
    assert reset.success, reset.error
    state = tool.execute(action="status").content["state"]
    assert state["current_stage"] == "review"
    assert len(state["checkpoints"]) == 1

    reset_default = tool.execute(action="reset")
    assert reset_default.success
    state = tool.execute(action="status").content["state"]
    assert state["current_stage"] == "ideation"


# ── 单环节独立模式 actions（不要求流水线已初始化）──────────────────────────

REVIEW_PAPER = "实验设置：我们在三个数据集上对比基线方法。结果见表2，准确率提升3.1%。"
REVIEW_TEXT = (
    "SUMMARY: 总体可接受\n"
    "[MAJOR] 缺少对照 | 未说明对照设置 | 补充对照 | 第3节 | 三个数据集上对比基线方法\n"
)


class _FakeLLM:
    def __init__(self, responder) -> None:
        self._responder = responder
        self.calls = []

    async def chat(self, messages):
        self.calls.append(messages)
        return SimpleNamespace(content=self._responder(messages))


def _seed_passport_artifact(db: Database, tmp_path: Path, project_id: str = "proj-1") -> None:
    run_dir = tmp_path / "passport"
    run_dir.mkdir(exist_ok=True)
    rows = [
        {"paper_key": "p1", "title": "Paper 1", "authors": ["Alice Zhang"], "year": "2020"},
        {"paper_key": "p2", "title": "Paper 2", "authors": ["Bob Li"], "year": "2021"},
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )
    repo = PipelineArtifactRepository(db)
    repo.ensure_schema()
    repo.record(
        project_id=project_id,
        stage="literature",
        kind="passport",
        path=str(run_dir) + ".zip",
    )


def _tool_with_llm(
    tmp_path: Path, responder, project_id: str = "proj-1"
) -> tuple:
    db = Database(str(tmp_path / "test.db"))
    llm = _FakeLLM(responder)
    tool = ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: project_id,
        llm_getter=lambda: llm,
    )
    return tool, db, llm


def test_citation_check_action_without_pipeline_state(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    result = tool.execute(
        action="citation_check", paper_content="正文 [cite:a] 与 [cite:a]。"
    )
    assert result.success, result.error
    content = result.content
    assert content["checked"] is False
    assert content["citation_count"] == 2
    assert content["cited_keys"] == ["a"]

    missing = tool.execute(action="citation_check")
    assert not missing.success
    assert "invalid_argument" in (missing.error or "")

    bad_style = tool.execute(action="citation_check", paper_content="x", style="mla")
    assert not bad_style.success
    assert "invalid_argument" in (bad_style.error or "")


def test_citation_check_action_with_passport_pool(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    _seed_passport_artifact(db, tmp_path)
    tool = ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: "proj-1",
    )
    result = tool.execute(
        action="citation_check", paper_content="正文 [cite:p1] 与 [cite:ghost]。"
    )
    assert result.success, result.error
    content = result.content
    assert content["checked"] is True
    assert content["paper_count"] == 2
    assert content["cited_keys"] == ["p1"]
    assert content["unknown_keys"] == ["ghost"]
    assert content["uncited_keys"] == ["p2"]
    assert len(content["references"]) == 1


def test_integrity_check_action_without_pipeline_state(tmp_path: Path) -> None:
    tool, _, llm = _tool_with_llm(
        tmp_path,
        lambda messages: json.dumps(
            {"verdict": "PASS", "reasoning": "ok"}, ensure_ascii=False
        ),
    )
    result = tool.execute(action="integrity_check", paper_content="稿子正文。")
    assert result.success, result.error
    report = result.content["report"]
    assert report["passed"] is True
    assert len(report["results"]) == 7
    assert report["grounding"] is None
    assert len(llm.calls) == 7

    missing = tool.execute(action="integrity_check")
    assert not missing.success
    assert "invalid_argument" in (missing.error or "")


def test_integrity_check_action_grounding_with_passport(tmp_path: Path) -> None:
    tool, db, _ = _tool_with_llm(
        tmp_path,
        lambda messages: json.dumps(
            {"verdict": "PASS", "reasoning": "ok"}, ensure_ascii=False
        ),
    )
    _seed_passport_artifact(db, tmp_path)
    result = tool.execute(
        action="integrity_check", paper_content="正文引用 [cite:ghost]。"
    )
    assert result.success, result.error
    report = result.content["report"]
    assert report["grounding"] == {
        "checked": True,
        "paper_count": 2,
        "unknown_keys": ["ghost"],
    }
    assert report["passed"] is False


def test_llm_actions_report_unavailable_when_no_llm(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "test.db"))
    tool = ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: "proj-1",
        llm_getter=lambda: None,
    )
    for action, kwargs in (
        ("integrity_check", {"paper_content": "正文"}),
        ("peer_review", {"paper_content": "正文"}),
        ("outline", {"research_question": "问题", "template_id": "imrad"}),
    ):
        result = tool.execute(action=action, **kwargs)
        assert not result.success
        assert "llm_unavailable" in (result.error or "")


def test_peer_review_action_without_pipeline_state(tmp_path: Path) -> None:
    tool, _, _ = _tool_with_llm(tmp_path, lambda messages: REVIEW_TEXT)
    result = tool.execute(
        action="peer_review", paper_content=REVIEW_PAPER, paper_title="测试论文"
    )
    assert result.success, result.error
    report = result.content["report"]
    assert report["decision"] in ("reject", "major", "minor", "accept")
    assert len(report["reviewer_reports"]) == 4
    assert report["grounding"] == {
        "checked": False,
        "paper_count": 0,
        "unbound_count": 0,
    }

    missing = tool.execute(action="peer_review")
    assert not missing.success
    assert "invalid_argument" in (missing.error or "")


def test_peer_review_action_grounding_with_passport(tmp_path: Path) -> None:
    tool, db, _ = _tool_with_llm(tmp_path, lambda messages: REVIEW_TEXT)
    _seed_passport_artifact(db, tmp_path)
    result = tool.execute(
        action="peer_review", paper_content=REVIEW_PAPER, paper_title="测试论文"
    )
    assert result.success, result.error
    report = result.content["report"]
    assert report["grounding"] == {
        "checked": True,
        "paper_count": 2,
        "unbound_count": 0,
    }


def test_peer_review_action_passes_venue_to_prompt(tmp_path: Path) -> None:
    tool, _, llm = _tool_with_llm(tmp_path, lambda messages: REVIEW_TEXT)
    result = tool.execute(
        action="peer_review",
        paper_content=REVIEW_PAPER,
        paper_title="测试论文",
        venue="Nature Machine Intelligence",
    )
    assert result.success, result.error
    prompts = [call[-1]["content"] for call in llm.calls]
    assert any("Nature Machine Intelligence" in prompt for prompt in prompts)


def test_outline_action_without_pipeline_state(tmp_path: Path) -> None:
    outline_json = json.dumps(
        {
            "title": "单环节大纲",
            "sections": [
                {
                    "id": "methodology",
                    "title": "方法",
                    "summary": "介绍方法",
                    "source_keys": ["p1", "ghost"],
                }
            ],
        },
        ensure_ascii=False,
    )
    tool, db, _ = _tool_with_llm(tmp_path, lambda messages: outline_json)
    _seed_passport_artifact(db, tmp_path)
    result = tool.execute(
        action="outline", research_question="LLM 幻觉检测", template_id="imrad"
    )
    assert result.success, result.error
    content = result.content
    assert content["title"] == "单环节大纲"
    assert content["template_id"] == "imrad"
    assert content["paper_count"] == 2
    assert content["sections"][0]["source_keys"] == ["p1"]
    assert content["rejected_keys"] == ["ghost"]

    missing = tool.execute(action="outline")
    assert not missing.success
    assert "invalid_argument" in (missing.error or "")

    bad_template = tool.execute(
        action="outline", research_question="问题", template_id="nope"
    )
    assert not bad_template.success
    assert "invalid_argument" in (bad_template.error or "")


def test_outline_action_uses_planning_outline_hint_fallback(
    tmp_path: Path,
) -> None:
    """护照无 outline.json 时，规划大纲（章节树）作为 outline_hint 注入。"""
    outline_json = json.dumps(
        {
            "title": "单环节大纲",
            "sections": [
                {
                    "id": "methodology",
                    "title": "方法",
                    "summary": "介绍方法",
                    "source_keys": ["p1"],
                }
            ],
        },
        ensure_ascii=False,
    )
    tool, db, llm = _tool_with_llm(tmp_path, lambda messages: outline_json)
    _seed_passport_artifact(db, tmp_path)
    from backend.research_pipeline.outline_store import PlanningOutlineRepository

    repo = PlanningOutlineRepository(db)
    repo.ensure_schema()
    repo.save(
        "proj-1",
        [
            {"id": "a", "title": "引言", "level": 1},
            {"id": "b", "title": "相关工作", "level": 2},
            {"id": "c", "title": "要点一", "level": 3},
        ],
    )
    result = tool.execute(
        action="outline", research_question="LLM 幻觉检测", template_id="imrad"
    )
    assert result.success, result.error
    prompts = [call[-1]["content"] for call in llm.calls]
    assert any(
        "文献流水线先验" in prompt
        and "引言" in prompt
        and "相关工作" in prompt
        and "要点一" not in prompt
        for prompt in prompts
    )


def test_llm_actions_work_inside_running_event_loop(tmp_path: Path) -> None:
    """WRITE_LOCAL 工具会被 agent 在事件循环内同步调用：asyncio.run 需走线程桥接。"""
    outline_json = json.dumps(
        {
            "title": "单环节大纲",
            "sections": [
                {"id": "methodology", "title": "方法", "summary": "m", "source_keys": []}
            ],
        },
        ensure_ascii=False,
    )
    pass_json = json.dumps({"verdict": "PASS", "reasoning": "ok"}, ensure_ascii=False)

    async def _run_all():
        results = []
        scenarios = (
            (lambda m: pass_json, {"action": "integrity_check", "paper_content": "正文"}),
            (
                lambda m: REVIEW_TEXT,
                {"action": "peer_review", "paper_content": REVIEW_PAPER},
            ),
            (
                lambda m: outline_json,
                {
                    "action": "outline",
                    "research_question": "问题",
                    "template_id": "imrad",
                },
            ),
        )
        for idx, (responder, kwargs) in enumerate(scenarios):
            db = Database(str(tmp_path / f"loop-{idx}.db"))
            llm = _FakeLLM(responder)
            tool = ResearchPipelineTool(
                policy=ToolPolicy(workspace_root=str(tmp_path)),
                db_getter=lambda db=db: db,
                project_id_getter=lambda: "proj-1",
                llm_getter=lambda llm=llm: llm,
            )
            results.append(tool.execute(**kwargs))
        return results

    results = asyncio.run(_run_all())
    for result in results:
        assert result.success, result.error
    assert results[0].content["report"]["passed"] is True
    assert results[1].content["report"]["decision"] in (
        "reject",
        "major",
        "minor",
        "accept",
    )
    assert results[2].content["title"] == "单环节大纲"


def test_fact_check_action_judges_with_passport(tmp_path: Path) -> None:
    tool, db, llm = _tool_with_llm(
        tmp_path,
        lambda messages: json.dumps(
            {
                "verdict": "supported",
                "basis": "摘要支持",
                "correction": "",
                "sources": ["p1", "ghost"],
            },
            ensure_ascii=False,
        ),
    )
    run_dir = tmp_path / "fact-check-passport"
    run_dir.mkdir(exist_ok=True)
    rows = [
        {
            "paper_key": "p1",
            "title": "Paper 1",
            "authors": ["Alice Zhang"],
            "year": "2020",
            "abstract": "大语言模型在长文本任务上容易产生事实性幻觉。",
        }
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    repo = PipelineArtifactRepository(db)
    repo.ensure_schema()
    repo.record(
        project_id="proj-1",
        stage="literature",
        kind="passport",
        path=str(run_dir) + ".zip",
    )
    result = tool.execute(
        action="fact_check", paper_content="大语言模型会产生幻觉现象。"
    )
    assert result.success, result.error
    report = result.content["report"]
    item = report["claims"][0]
    assert item["verdict"] == "supported"
    assert item["sources"] == ["p1"]
    assert report["summary"]["supported"] == 1
    assert len(llm.calls) == 1


def test_fact_check_action_errors(tmp_path: Path) -> None:
    tool, _, llm = _tool_with_llm(tmp_path, lambda messages: "{}")
    missing = tool.execute(action="fact_check")
    assert not missing.success
    assert "invalid_argument" in (missing.error or "")

    # 无文献池 → 不调 LLM，直接 unverifiable
    result = tool.execute(
        action="fact_check", paper_content="大语言模型会产生幻觉现象。"
    )
    assert result.success, result.error
    assert llm.calls == []
    report = result.content["report"]
    assert report["claims"][0]["verdict"] == "unverifiable"
    assert "llm_error" not in report["claims"][0]["basis"]

    db = Database(str(tmp_path / "nollm.db"))
    no_llm = ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: "proj-1",
        llm_getter=lambda: None,
    )
    failed = no_llm.execute(
        action="fact_check", paper_content="大语言模型会产生幻觉现象。"
    )
    assert not failed.success
    assert "llm_unavailable" in (failed.error or "")


def test_jump_action_forward_and_clamped(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="jump", target_stage="revision", reason="已有初稿")
    assert result.success, result.error
    state = result.content["state"]
    assert state["current_stage"] == "pre_integrity"
    statuses = {}
    for cp in state["checkpoints"]:
        statuses.setdefault(cp["stage"], cp["status"])
    assert statuses["literature"] == "skipped"


def test_jump_action_requires_target(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="jump")
    assert not result.success
    assert "target_stage" in result.error


def test_complete_action_marks_completed(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    assert tool.execute(action="init").success
    result = tool.execute(action="complete")
    assert result.success, result.error
    assert result.content["state"]["status"] == "completed"


def test_entry_suggestion_action(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    result = tool.execute(action="entry_suggestion")
    assert result.success, result.error
    assert result.content["initialized"] is False
    assert result.content["recommended_stage"] == "ideation"

    assert tool.execute(action="init").success
    result2 = tool.execute(action="entry_suggestion")
    assert result2.success, result2.error
    assert result2.content["initialized"] is True


def test_reset_action_preserves_project_config(tmp_path: Path) -> None:
    from backend.data.database import Database
    from backend.research_pipeline.checkpoints import init_pipeline
    from backend.research_pipeline.store import PipelineStateRepository

    db = Database(str(tmp_path / "test.db"))
    repo = PipelineStateRepository(db)
    repo.ensure_schema()
    repo.save(init_pipeline("proj-1", max_revision_rounds=4, auto_advance=True))

    tool = ResearchPipelineTool(
        policy=ToolPolicy(workspace_root=str(tmp_path)),
        db_getter=lambda: db,
        project_id_getter=lambda: "proj-1",
    )
    result = tool.execute(action="reset")
    assert result.success, result.error
    state = result.content["state"]
    assert state["max_revision_rounds"] == 4
    assert state["auto_advance"] is True
    assert state["auto_advance_streak"] == 0
