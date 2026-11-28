# ruff: noqa: UP006, UP007, UP035, UP045
"""literature_pipeline 一等工具的行为测试（T9）。

覆盖：create/next/status/list 的正常路径、workspace 缺省、越界 run_id、
错误映射、run_id 冲突后缀、以及六处登记中的 lazy export / bundle 注册。
"""
from __future__ import annotations

import datetime
import json
import types
from pathlib import Path

from backend.domain.risk import RiskClass
from backend.domain.tool_policy import ToolPolicy
from backend.tools.literature_pipeline_tool import LiteraturePipelineTool


def _tool(workspace: Path) -> LiteraturePipelineTool:
    return LiteraturePipelineTool(policy=ToolPolicy(workspace_root=str(workspace)))


def _snapshot(root: Path) -> list:
    """run 树快照：相对路径排序列表（文件与目录都算）。"""
    return sorted(str(path.relative_to(root)) for path in root.rglob("*"))


def _create(tool: LiteraturePipelineTool, topic: str = "大模型检索增强") -> str:
    result = tool.execute(action="create", payload={"topic": topic, "site_id": "xueshu789"})
    assert result.success, result.error
    return str(result.content["run_id"])


def test_create_returns_run_contract(tmp_path: Path) -> None:
    tool = _tool(tmp_path)

    result = tool.execute(action="create", payload={"topic": "文献综述", "site_id": "xueshu789"})

    assert result.success, result.error
    assert result.error is None
    assert result.content["contract_version"] == 1
    run_dir = Path(result.content["run_dir"])
    assert run_dir.is_dir()
    assert (run_dir / "meta.json").is_file()


def test_create_requires_topic(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="create", payload={})

    assert not result.success
    assert "topic" in (result.error or "")


def test_create_collision_uses_suffix(
    tmp_path: Path, monkeypatch
) -> None:
    """固定时钟下，同一秒内第二次 create 撞目录 → 追加 `-2` 后缀。"""

    class _FixedDatetime:
        @staticmethod
        def now(tz=None):
            return datetime.datetime(2026, 1, 2, 3, 4, 5, tzinfo=tz)

    shim = types.SimpleNamespace(
        datetime=_FixedDatetime, timezone=datetime.timezone,
    )
    monkeypatch.setattr(
        "backend.tools.literature_pipeline_tool.datetime", shim,
    )

    tool = _tool(tmp_path)
    first = _create(tool, "题目甲")
    second = _create(tool, "题目乙")

    assert first == "20260102-030405"
    assert second == f"{first}-2"
    root = tmp_path / ".sage" / "literature_runs"
    assert (root / first).is_dir()
    assert (root / second).is_dir()


def test_next_after_create_is_scope_confirm_user_step(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)

    step = tool.execute(action="next", run_id=run_id)

    assert step.success, step.error
    assert step.content["kind"] == "user_step"
    assert step.content["stage"] == "scope_confirm"


def test_read_only_actions_do_not_mutate_run_tree(tmp_path: Path) -> None:
    """next / status / list 都必须零副作用（不新增、不改写任何文件）。"""
    tool = _tool(tmp_path)
    run_id = _create(tool)
    root = tmp_path / ".sage" / "literature_runs"
    before = _snapshot(root)

    for action in ("next", "status"):
        result = tool.execute(action=action, run_id=run_id)
        assert result.success, (action, result.error)

    listed = tool.execute(action="list")
    assert listed.success, listed.error

    assert _snapshot(root) == before


def test_status_returns_run_status_and_recovery(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool, "主题")

    status = tool.execute(action="status", run_id=run_id)

    assert status.success, status.error
    assert status.content["run_id"] == run_id
    assert status.content["topic"] == "主题"
    assert status.content["status"] == "active"
    assert status.content["created_at"]
    assert "papers" in status.content["run_status"]
    assert isinstance(status.content["recovery"], dict)


def test_list_empty_when_no_root(tmp_path: Path) -> None:
    listed = _tool(tmp_path).execute(action="list")

    assert listed.success, listed.error
    assert listed.content == {"runs": [], "skipped": 0}
    # 只读 list 不得为扫描而创建 .sage/ 目录。
    assert not (tmp_path / ".sage").exists()


def test_list_reports_runs_and_skips_corrupt_dirs(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)
    root = tmp_path / ".sage" / "literature_runs"
    broken = root / "broken-run"
    broken.mkdir(parents=True)
    (broken / "meta.json").write_text("{not-json", encoding="utf-8")

    listed = tool.execute(action="list")

    assert listed.success, listed.error
    rows = listed.content["runs"]
    assert [row["run_id"] for row in rows] == [run_id]
    assert rows[0]["updated_at"]
    assert listed.content["skipped"] == 1


def test_prepare_missing_input_maps_to_pipeline_error(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)

    # search 依赖 scope.json；未写 scope 时 prepare 应报 missing_input。
    prepared = tool.execute(action="prepare", run_id=run_id, payload={"stage": "search"})

    assert not prepared.success
    assert (prepared.error or "").startswith("pipeline_error:missing_input")


def test_prepare_and_record_roundtrip(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)
    rd = tmp_path / ".sage" / "literature_runs" / run_id
    # 写 scope.json，满足 search 阶段输入契约。
    (rd / "scope.json").write_text(
        json.dumps({"answer": "聚焦 RAG 评测"}, ensure_ascii=False), encoding="utf-8",
    )

    prepared = tool.execute(action="prepare", run_id=run_id, payload={"stage": "search"})
    assert prepared.success, prepared.error
    request_id = prepared.content["request_id"]

    recorded = tool.execute(
        action="record",
        run_id=run_id,
        payload={"stage": "search", "result": {"request_id": request_id}},
    )

    assert recorded.success, recorded.error
    # 空 artifacts → 发布零产物；metadata_not_tampered 校验通过 → code == "ok"。
    assert recorded.content["ok"] is True
    assert recorded.content["code"] == "ok"
    assert recorded.content["published"] == []
    assert (rd / "provenance" / "search" / "receipt.json").is_file()


def test_run_command_missing_outline_maps_to_pipeline_error(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)

    ran = tool.execute(action="run", run_id=run_id, payload={"stage": "assemble"})

    assert not ran.success
    assert (ran.error or "").startswith("pipeline_error:")


def test_validate_returns_report(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _create(tool)

    report = tool.execute(action="validate", run_id=run_id, payload={"stage": "search"})

    assert report.success, report.error
    assert set(report.content) >= {"passed", "warned", "failed", "findings"}


def test_path_escape_run_id_rejected(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="next", run_id="../../etc")

    assert not result.success
    assert "path_escape" in (result.error or "")


def test_unknown_action_rejected(tmp_path: Path) -> None:
    result = _tool(tmp_path).execute(action="frobnicate")

    assert not result.success
    assert "action" in (result.error or "")


def test_unbound_workspace_errors_for_every_action() -> None:
    tool = LiteraturePipelineTool(policy=ToolPolicy())  # workspace_root=None

    for action in ("create", "next", "prepare", "record", "run", "validate", "status", "list"):
        result = tool.execute(action=action)
        assert not result.success, action
        assert (result.error or "").startswith("workspace_unavailable"), action


def test_risk_declared_write_local() -> None:
    assert LiteraturePipelineTool.risk is RiskClass.WRITE_LOCAL


def test_lazy_export_and_bundle_registration() -> None:
    from backend.domain.tool_names import ALL_BUILTIN_TOOL_NAMES
    from backend.tools import LiteraturePipelineTool as Exported

    assert Exported is LiteraturePipelineTool
    assert "literature_pipeline" in ALL_BUILTIN_TOOL_NAMES

    from backend.tools import register_all_tools
    from backend.tools.registry import ToolRegistry

    registry = ToolRegistry()
    register_all_tools(registry)
    assert "literature_pipeline" in registry.list_names()
    assert registry.risk_of("literature_pipeline") is RiskClass.WRITE_LOCAL
