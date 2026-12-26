# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""M2 回归：计划依赖图规范化 / 校验 / 构造映射（会话 f62999e2 复盘）。

故障回顾：
- ``legacy_routes`` decompose 路径把内部 ``task-<uuid12>`` id 写进计划项
  ``depends_on``（计划任务编号是 t1..tN）→ 8 个任务依赖全部悬空，波次调度、
  级联失败、上游产出注入全部失效；
- plan_json 往返后 depends_on 退化成字符串 ``"['task-…']"``，消费端逐字符
  迭代后过滤为空。
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from backend.orchestration.plan_graph import (
    coerce_depends_on,
    normalize_plan_items,
    sanitize_plan_graph,
    sanitize_plan_tasks,
    validate_plan_graph,
)
from backend.orchestration.plan_items import (
    build_decomposed_plan_items,
    build_plan_items,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# coerce_depends_on / normalize_plan_items
# ---------------------------------------------------------------------------


def test_coerce_depends_on_shapes():
    assert coerce_depends_on(None) == []
    assert coerce_depends_on([]) == []
    assert coerce_depends_on(["t1", "t2"]) == ["t1", "t2"]
    assert coerce_depends_on(("t1",)) == ["t1"]
    # 字符串化列表（f62999e2 实测落库形态）
    assert coerce_depends_on("['task-4b4dc1e88931']") == ["task-4b4dc1e88931"]
    assert coerce_depends_on('["t1", "t2"]') == ["t1", "t2"]
    # 非字面量字符串按单条依赖保留（交给下游校验暴露，不静默吞）
    assert coerce_depends_on("t1") == ["t1"]
    assert coerce_depends_on("  ") == []
    # 垃圾类型 → []
    assert coerce_depends_on(123) == []
    assert coerce_depends_on({"t1": True}) == []


def test_normalize_plan_items_fills_depends_on_list():
    items = [
        {"task_id": "t1", "goal": "g1"},
        {"task_id": "t2", "depends_on": "['t1']"},
    ]
    out = normalize_plan_items(items)
    # 原项无 depends_on 键时不注入（保持 JSON 逐字不变；消费端缺省视为 []）
    assert "depends_on" not in out[0]
    assert out[1]["depends_on"] == ["t1"]
    # 浅拷贝，不改原 dict
    assert "depends_on" not in items[0]


# ---------------------------------------------------------------------------
# validate_plan_graph / sanitize_plan_graph
# ---------------------------------------------------------------------------


def test_validate_plan_graph_accepts_valid_dag():
    items = [
        {"task_id": "t1", "depends_on": []},
        {"task_id": "t2", "depends_on": ["t1"]},
        {"task_id": "t3", "depends_on": ["t1", "t2"]},
    ]
    assert validate_plan_graph(items) == []


def test_validate_plan_graph_reports_dangling_self_cycle_dups():
    dangling = [
        {"task_id": "t1", "depends_on": []},
        {"task_id": "t2", "depends_on": ["task-4b4dc1e88931"]},
    ]
    errors = validate_plan_graph(dangling)
    assert any("悬空依赖" in e and "task-4b4dc1e88931" in e for e in errors)

    self_dep = [{"task_id": "t1", "depends_on": ["t1"]}]
    assert any("自依赖" in e for e in validate_plan_graph(self_dep))

    cycle = [
        {"task_id": "t1", "depends_on": ["t2"]},
        {"task_id": "t2", "depends_on": ["t1"]},
    ]
    assert any("环" in e for e in validate_plan_graph(cycle))

    dups = [
        {"task_id": "t1", "depends_on": []},
        {"task_id": "t1", "depends_on": []},
    ]
    assert any("重复" in e for e in validate_plan_graph(dups))

    non_list = [{"task_id": "t1", "depends_on": "['t1']"}]
    assert any("字符串列表" in e for e in validate_plan_graph(non_list))


def test_sanitize_plan_graph_prunes_invalid_edges():
    items = [
        {"task_id": "t1", "depends_on": ["t1"]},  # 自依赖
        {"task_id": "t2", "depends_on": ["t1", "ghost"]},  # 悬空
        {"task_id": "t3", "depends_on": "['t2']"},  # 字符串化
        {"task_id": "t4", "depends_on": ["t3", "t1"]},
    ]
    cleaned, warnings = sanitize_plan_graph(items)
    by_id = {item["task_id"]: item for item in cleaned}
    assert by_id["t1"]["depends_on"] == []
    assert by_id["t2"]["depends_on"] == ["t1"]
    assert by_id["t3"]["depends_on"] == ["t2"]
    assert by_id["t4"]["depends_on"] == ["t3", "t1"]
    assert any("自依赖" in w for w in warnings)
    assert any("悬空" in w for w in warnings)


def test_sanitize_plan_graph_breaks_cycles_by_dropping_edge():
    items = [
        {"task_id": "t1", "depends_on": ["t2"]},
        {"task_id": "t2", "depends_on": ["t1"]},
    ]
    cleaned, warnings = sanitize_plan_graph(items)
    by_id = {item["task_id"]: item for item in cleaned}
    # 后声明的边 t2→t1 被剪（t1→t2 先入图），图恢复无环。
    assert by_id["t1"]["depends_on"] == ["t2"]
    assert by_id["t2"]["depends_on"] == []
    assert validate_plan_graph(cleaned) == []
    assert any("成环" in w for w in warnings)


# ---------------------------------------------------------------------------
# plan_items 构造（f62999e2 核心回归：blocked_by 内部 id → tN 映射）
# ---------------------------------------------------------------------------


def _fake_plan_task(task_id, *, blocked_by=None, parent=None, depth=0):
    return SimpleNamespace(
        task_id=task_id,
        name="n",
        description=f"goal of {task_id}",
        blocked_by=list(blocked_by or []),
        parent_task_id=parent,
        depth=depth,
        parameters={"agent_hint": "researcher", "writes": []},
    )


def test_build_decomposed_plan_items_maps_internal_ids_to_tn():
    """blocked_by 里是 task-<uuid12> —— 必须映射为 t1..tN 而非原样透传。"""
    tasks = [
        _fake_plan_task("task-4b4dc1e88931"),
        _fake_plan_task("task-2f686f451f8e", blocked_by=["task-4b4dc1e88931"]),
        _fake_plan_task(
            "task-443ee4fcb8c4",
            blocked_by=["task-2f686f451f8e"],
            parent="task-4b4dc1e88931",
            depth=1,
        ),
    ]
    items = build_decomposed_plan_items(tasks)
    by_id = {it["task_id"]: it for it in items}
    assert by_id["t1"]["depends_on"] == []
    assert by_id["t2"]["depends_on"] == ["t1"]
    assert by_id["t3"]["depends_on"] == ["t2"]
    assert by_id["t3"]["parent_task_id"] == "t1"
    # 映射后计划依赖图必须合法（历史故障下这里是悬空依赖）
    assert validate_plan_graph(items) == []


def test_build_plan_items_override_normalizes_and_prunes_cycle():
    override = [
        {"task_id": "t1", "goal": "a", "depends_on": []},
        {"task_id": "t2", "goal": "b", "depends_on": "['t1']"},
        {"task_id": "t3", "goal": "c", "depends_on": ["t2", "ghost"]},
    ]
    items = build_plan_items(plan_override=override, plan_tasks=[])
    by_id = {it["task_id"]: it for it in items}
    assert by_id["t2"]["depends_on"] == ["t1"]
    assert by_id["t3"]["depends_on"] == ["t2"]
    assert validate_plan_graph(items) == []


# ---------------------------------------------------------------------------
# dispatcher 读侧：历史字符串化 depends_on 归一 + 上游产出注入恢复
# ---------------------------------------------------------------------------


def _mk_dispatcher(tmp_path, monkeypatch, tasks):
    from backend.data import database as db_mod
    from backend.orchestration.chat_dispatcher import ChatDispatcher

    db = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()
    d = ChatDispatcher(
        stream_id="s1",
        entry_queue=asyncio.Queue(),
        run_id="orch-plan-graph-test",
    )
    d.init_orch_run(
        session_id="s-pg", plan_json=json.dumps({"tasks": tasks}, ensure_ascii=False)
    )
    d._ensure_plan_loaded()
    return d


def test_ensure_plan_loaded_normalizes_stringified_depends_on(tmp_path, monkeypatch):
    tasks = [
        {"task_id": "t1", "agent_id": "researcher", "goal": "g1"},
        {
            "task_id": "t2",
            "agent_id": "researcher",
            "goal": "g2",
            # 历史 run 实测落库形态：字符串化列表
            "depends_on": "['t1']",
        },
    ]
    d = _mk_dispatcher(tmp_path, monkeypatch, tasks)
    assert d._plan_by_id["t2"]["depends_on"] == ["t1"]
    assert d._plan_deps_map() == {"t1": [], "t2": ["t1"]}


def test_upstream_results_block_reaches_done_dependency(tmp_path, monkeypatch):
    tasks = [
        {"task_id": "t1", "agent_id": "researcher", "goal": "g1"},
        {"task_id": "t2", "agent_id": "researcher", "goal": "g2", "depends_on": ["t1"]},
    ]
    d = _mk_dispatcher(tmp_path, monkeypatch, tasks)
    d._states["t1"] = SimpleNamespace(
        task_id="t1",
        agent_id="researcher",
        status="done",
        output="上游发现：仓库可读，共 7618 文件",
        error=None,
    )
    block = d._upstream_results_block("t2")
    assert "上游发现：仓库可读" in block
    assert "### t1（researcher）" in block
    # M11: 上游块标注快照可能过期 + untrusted 包裹
    assert "上游数据快照，可能已过期" in block
    assert '<subagent_result trust="untrusted_data">' in block


def test_sanitize_plan_tasks_normalizes_and_logs_warnings():
    class _Logger:
        def __init__(self):
            self.calls = []

        def warning(self, msg, *args):
            self.calls.append(msg % args if args else msg)

    logger = _Logger()
    cleaned = sanitize_plan_tasks(
        [{"task_id": "t2", "depends_on": "['t1', 'ghost']"}],
        logger=logger,
        run_id="orch-x",
    )
    # 容错归一保留原边（不剪边 —— 悬空依赖运行期由 _states 过滤）。
    assert cleaned[0]["depends_on"] == ["t1", "ghost"]
    assert any("orch-x" in c and "悬空" in c for c in logger.calls)
