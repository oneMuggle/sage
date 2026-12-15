# ruff: noqa: UP006, UP007, UP035, UP045
"""research_pipeline 一等工具的行为测试。

覆盖：未初始化 status、幂等 init、confirm→advance 正常路径、未确认不可推进、
MANDATORY 阶段不可跳过、REVIEW 决策推断、产物登记白名单、project_id 缺省解析。
"""
from __future__ import annotations

import threading
from pathlib import Path

from backend.data.database import Database
from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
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
