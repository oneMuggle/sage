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
from backend.literature.pipeline.recovery import degraded_banner_line
from backend.tools.base import ToolResult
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
        payload={
            "stage": "search",
            "result": {
                "request_id": request_id,
                "artifacts": {
                    "query_log.jsonl": [
                        {"query": "q", "site_id": "xueshu789",
                         "result_count": 1, "at": "now"},
                    ],
                },
            },
        },
    )

    assert recorded.success, recorded.error
    # 发布一个真实产物；papers.jsonl 不存在 → metadata_not_tampered 校验通过 → code == "ok"。
    assert recorded.content["ok"] is True
    assert recorded.content["code"] == "ok"
    assert recorded.content["published"] == ["query_log.jsonl"]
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
    # 2026-12-27 P1-2: literature_research 组默认延迟 —— 显式加载后再断言。
    from backend.tools.tool_groups import get_deferred_group_manager

    _mgr = get_deferred_group_manager(registry)
    if _mgr is not None:
        _mgr.load("literature_research")
    assert "literature_pipeline" in registry.list_names()
    assert registry.risk_of("literature_pipeline") is RiskClass.WRITE_LOCAL


# ── Step 10: e2e 契约测试 ────────────────────────────────────


def _prepare_and_record(
    tool: LiteraturePipelineTool, run_id: str, stage: str, artifacts: dict,
) -> ToolResult:
    """prepare → record 一个 LLM 阶段；工具层失败即断言失败，返回 record 结果。

    只断言**工具层**（``success``）；领域层结论（``ok`` / ``code``）由调用方断言，
    两层语义互不替代（R10-2）。
    """
    prepared = tool.execute(action="prepare", run_id=run_id, payload={"stage": stage})
    assert prepared.success, prepared.error
    request_id = prepared.content["request_id"]
    recorded = tool.execute(
        action="record",
        run_id=run_id,
        payload={
            "stage": stage,
            "result": {"request_id": request_id, "artifacts": artifacts},
        },
    )
    assert recorded.success, recorded.error
    return recorded


def test_e2e_full_flow_until_assemble(tmp_path: Path) -> None:
    """正常全流程：create → scope → search → evidence → outline → 分节 → assemble。"""
    tool = _tool(tmp_path)
    run_id = _create(tool)
    run_dir = tmp_path / ".sage" / "literature_runs" / run_id

    # scope_confirm：写入答复后 next 推进到 search。
    (run_dir / "scope.json").write_text(
        json.dumps({"answer": "聚焦 X"}, ensure_ascii=False), encoding="utf-8",
    )
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["stage"] == "search"

    # search：papers 必须含 p1、p2 —— evidence 满足门槛要求 ≥2 个不同 paper_key（R10-3）。
    search = _prepare_and_record(tool, run_id, "search", {
        "query_log.jsonl": [
            {"query": "q", "site_id": "s", "result_count": 2, "at": "now"},
        ],
        "papers.jsonl": [
            {"paper_key": "p1", "title": "T1", "authors": ["A"]},
            {"paper_key": "p2", "title": "T2", "authors": ["B"]},
        ],
    })
    assert search.content["ok"] is True
    assert search.content["code"] == "ok"

    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["stage"] == "evidence"

    # evidence：≥3 条且 ≥2 个不同 paper_key，至少一条指向 p2（R10-3）。
    evidence = _prepare_and_record(tool, run_id, "evidence", {
        "evidence.jsonl": [
            {"evidence_id": "e1", "paper_key": "p1", "kind": "finding", "text": "x"},
            {"evidence_id": "e2", "paper_key": "p1", "kind": "finding", "text": "y"},
            {"evidence_id": "e3", "paper_key": "p2", "kind": "quote", "text": "z"},
        ],
    })
    assert evidence.content["ok"] is True
    assert evidence.content["code"] == "ok"

    # evidence 满足门槛后 next 必须推进到 outline（R10-3 的核心断言）。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["stage"] == "outline"

    # outline
    outline = _prepare_and_record(tool, run_id, "outline", {
        "outline.json": {"title": "t", "sections": [{"id": "intro", "title": "引言"}]},
    })
    assert outline.content["ok"] is True
    assert outline.content["code"] == "ok"

    # draft_section_intro（动态阶段）
    draft_section = _prepare_and_record(tool, run_id, "draft_section_intro", {
        "draft_sections/intro.md": "# 引言\n\n正文 [cite:p1]",
    })
    assert draft_section.content["ok"] is True
    assert draft_section.content["code"] == "ok"

    # assemble（命令阶段，run action）
    assembled = tool.execute(action="run", run_id=run_id, payload={"stage": "assemble"})
    assert assembled.success, assembled.error
    assert assembled.content["ok"] is True
    assert (run_dir / "draft.md").is_file()


def test_e2e_degraded_path_five_markings(tmp_path: Path) -> None:
    """降级路径：evidence 两连败耗尽质量预算 → 五项降级标记齐全（R10-4/R10-5）。

    五项标记缺一不可，且**不得**在测试里手工补写任何标记文件 —— 缺项即实现缺陷（R10-5）。
    """
    tool = _tool(tmp_path)
    run_id = _create(tool)
    run_dir = tmp_path / ".sage" / "literature_runs" / run_id
    meta_path = run_dir / "meta.json"

    (run_dir / "scope.json").write_text(
        json.dumps({"answer": "聚焦 P"}, ensure_ascii=False), encoding="utf-8",
    )

    # search：合法文献池（p1、p2）。
    search = _prepare_and_record(tool, run_id, "search", {
        "query_log.jsonl": [
            {"query": "q", "site_id": "s", "result_count": 2, "at": "now"},
        ],
        "papers.jsonl": [
            {"paper_key": "p1", "title": "T1", "authors": ["A"]},
            {"paper_key": "p2", "title": "T2", "authors": ["B"]},
        ],
    })
    assert search.content["ok"] is True
    assert search.content["code"] == "ok"

    # evidence 第 1 次失败：指向不存在的 ghost → 已发布但校验失败，不降级（预算 1/2）。
    prepared = tool.execute(action="prepare", run_id=run_id, payload={"stage": "evidence"})
    assert prepared.success, prepared.error
    ev_rid = prepared.content["request_id"]
    first = tool.execute(action="record", run_id=run_id, payload={
        "stage": "evidence",
        "result": {"request_id": ev_rid, "artifacts": {"evidence.jsonl": [
            {"evidence_id": "e1", "paper_key": "ghost", "kind": "finding", "text": "x"},
        ]}},
    })
    assert first.success, first.error
    assert first.content["ok"] is False
    assert first.content["code"] == "published_failed_validation"
    assert json.loads(meta_path.read_text(encoding="utf-8"))["status"] == "active"

    # evidence 第 2 次失败：换成**不同内容** ghost2，避免命中 5a 幂等重放而不消耗预算。
    second = tool.execute(action="record", run_id=run_id, payload={
        "stage": "evidence",
        "result": {"request_id": ev_rid, "artifacts": {"evidence.jsonl": [
            {"evidence_id": "e1", "paper_key": "ghost2", "kind": "finding", "text": "x"},
        ]}},
    })
    assert second.success, second.error
    assert second.content["ok"] is False
    assert second.content["code"] == "degraded"
    # 标记 1/5：meta.status 由 mark_degraded 写出。
    assert json.loads(meta_path.read_text(encoding="utf-8"))["status"] == "completed_degraded"
    # 标记 2/5：provenance/degraded.json 由 mark_degraded 写出。
    assert (run_dir / "provenance" / "degraded.json").is_file()

    # 降级后仍沿 next 前进：evidence 阶段被跳过，返回 outline 的 LLM 步（不是 terminal）。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["kind"] == "llm_step"
    assert step.content["stage"] == "outline"

    # 下游产出：outline + 分节稿 → assemble → draft.md（gates/export 的输入契约）。
    outline = _prepare_and_record(tool, run_id, "outline", {
        "outline.json": {"title": "t", "sections": [{"id": "intro", "title": "引言"}]},
    })
    assert outline.content["ok"] is True
    assert outline.content["code"] == "ok"
    draft_section = _prepare_and_record(tool, run_id, "draft_section_intro", {
        "draft_sections/intro.md": "# 引言\n\n正文 [cite:p1]",
    })
    assert draft_section.content["ok"] is True
    assert draft_section.content["code"] == "ok"

    # outline + 分节稿记录后，next 前进到 assemble 命令步。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["kind"] == "command"
    assert step.content["stage"] == "assemble"

    assembled = tool.execute(action="run", run_id=run_id, payload={"stage": "assemble"})
    assert assembled.success, assembled.error
    assert (run_dir / "draft.md").is_file()

    # assemble 完成后，next 前进到 gates 命令步。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["kind"] == "command"
    assert step.content["stage"] == "gates"

    # gates：verification.json 被强制改写为 ok=false，failed_validators 从 degraded.json 反推。
    gates = tool.execute(action="run", run_id=run_id, payload={"stage": "gates"})
    assert gates.success, gates.error
    assert gates.content["ok"] is False
    verification = json.loads((run_dir / "verification.json").read_text(encoding="utf-8"))
    # 标记 3/5：verification.json.ok == false。
    assert verification["ok"] is False
    # 标记 4/5：failed_validators 非空且含证据校验器（不要求全等：门禁失败会额外并入 gate_checks）。
    assert "evidence_keys_resolve" in verification["failed_validators"]

    # gates 完成后，next 前进到 export 命令步（降级 run 不再重发 gates）。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["kind"] == "command"
    assert step.content["stage"] == "export"

    # export：补最后两项标记。
    exported = tool.execute(action="run", run_id=run_id, payload={"stage": "export"})
    assert exported.success, exported.error
    # 标记 5a/5：核验报告首行严格等于降级横幅（R10-7：不得用 in / startswith）。
    report_md = (run_dir / "export" / "verification_report.md").read_text(encoding="utf-8")
    assert report_md.splitlines()[0] == degraded_banner_line()
    # 标记 5b/5：references.json.degraded 严格为 True。
    references = json.loads(
        (run_dir / "export" / "references.json").read_text(encoding="utf-8")
    )
    assert references["degraded"] is True

    # export 完成后全部阶段满足，next 返回降级终态。
    step = tool.execute(action="next", run_id=run_id)
    assert step.success, step.error
    assert step.content["kind"] == "terminal"
    assert step.content["terminal_state"] == "completed_degraded"


# ── prisma 分支：PRISMA 系统综述筛选 ──────────────────────────


def _seed_prisma_run(tool: LiteraturePipelineTool, tmp_path: Path) -> str:
    run_id = _create(tool, topic="LLM 幻觉检测")
    run_dir = tmp_path / ".sage" / "literature_runs" / run_id
    papers = [
        {
            "paper_key": "p1",
            "title": "LLM Hallucination Survey",
            "authors": ["Alice Zhang"],
            "year": "2024",
            "abstract": "",
        },
        {
            "paper_key": "p2",
            "title": "Old Study",
            "authors": ["Bob Li"],
            "year": "2010",
            "abstract": "",
        },
    ]
    (run_dir / "papers.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in papers) + "\n",
        encoding="utf-8",
    )
    return run_id


def test_prisma_action_screens_persists_and_accepts_overrides(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    run_id = _seed_prisma_run(tool, tmp_path)

    result = tool.execute(
        action="prisma",
        run_id=run_id,
        payload={
            "criteria": {"include_keywords": ["LLM"], "min_year": 2020},
            "overrides": [
                {"paper_key": "p2", "decision": "include", "reason": "经典奠基工作"}
            ],
        },
    )
    assert result.success, result.error
    content = result.content
    assert content["flow"]["studies_included"] == 2
    assert content["flow"]["records_screened"] == 2
    decisions = {item["paper_key"]: item for item in content["items"]}
    assert decisions["p2"]["decision"] == "include"
    assert decisions["p2"]["reason"] == "经典奠基工作"
    run_dir = tmp_path / ".sage" / "literature_runs" / run_id
    assert (run_dir / "prisma_screening.json").is_file()


def test_prisma_action_errors_on_empty_pool_and_bad_decision(tmp_path: Path) -> None:
    tool = _tool(tmp_path)
    empty_run = _create(tool, topic="空池")
    empty = tool.execute(action="prisma", run_id=empty_run, payload={})
    assert not empty.success
    assert "invalid_state" in (empty.error or "")

    run_id = _seed_prisma_run(tool, tmp_path)
    bad = tool.execute(
        action="prisma",
        run_id=run_id,
        payload={"overrides": [{"paper_key": "p1", "decision": "maybe"}]},
    )
    assert not bad.success
    assert "invalid_argument" in (bad.error or "")

    missing = tool.execute(action="prisma", payload={})
    assert not missing.success
    assert "run_id" in (missing.error or "")
