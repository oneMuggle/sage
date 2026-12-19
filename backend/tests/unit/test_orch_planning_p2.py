"""P2（2026-12-18）：任务规划长尾单测。

- 模板 / LLM 验收标准（acceptance）贯通：``build_template_raw_tasks`` 保留
  结构化 acceptance → ``sanitize_llm_plan_tasks`` 写入 ``parameters["acceptance"]``；
- task_review prompt 验收标准节（有 / 无 criteria 旧行为逐字不变）；
- LaneExecutor 签名探测 ``_callable_accepts_kwarg``；
- session_repo 的 session_todos 一致性：delete / purge_archived / fork_session。
"""

from __future__ import annotations

import pytest

from backend.data import database as db_mod
from backend.orchestration.plan_templates import (
    PlanTemplate,
    PlanTemplateTask,
    build_template_raw_tasks,
)
from backend.orchestration.planner import (
    MAX_ACCEPTANCE_CHARS,
    sanitize_llm_plan_tasks,
)
from backend.orchestration.task_review import (
    build_task_review_prompt,
    callable_accepts_kwarg,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# 模板 / LLM 验收标准贯通
# ---------------------------------------------------------------------------


def _template() -> PlanTemplate:
    return PlanTemplate(
        id="demo",
        name="示例",
        description="演示",
        match_keywords=("demo",),
        tasks=(
            PlanTemplateTask(id="t1", goal="第一步：{request}", acceptance="验收一"),
            PlanTemplateTask(
                id="t2",
                goal="第二步：{request}",
                acceptance="",
                depends_on=("t1",),
            ),
        ),
    )


def test_build_template_raw_tasks_keeps_structured_acceptance():
    raw = build_template_raw_tasks(
        _template(),
        [{"description": "细节一"}, {"description": "细节二"}],
        "目标",
    )
    assert raw[0]["acceptance"] == "验收一"
    assert "acceptance" not in raw[1]


def test_template_acceptance_survives_sanitize_into_parameters():
    raw = build_template_raw_tasks(_template(), [{"description": "细节一"}], "目标")
    tasks = sanitize_llm_plan_tasks(raw)
    assert tasks[0]["parameters"]["acceptance"] == "验收一"


def test_sanitize_acceptance_trims_clips_and_ignores_bad_values():
    tasks = sanitize_llm_plan_tasks(
        [
            {"title": "A", "description": "d", "acceptance": "  验收：单测通过  "},
            {"title": "B", "description": "d", "acceptance": "   "},
            {"title": "C", "description": "d", "acceptance": 123},
            {"title": "D", "description": "d"},
            {"title": "E", "description": "d", "acceptance": "x" * 800},
        ]
    )
    assert tasks[0]["parameters"]["acceptance"] == "验收：单测通过"
    for task in tasks[1:4]:
        assert "acceptance" not in task["parameters"]
    assert len(tasks[4]["parameters"]["acceptance"]) == MAX_ACCEPTANCE_CHARS


# ---------------------------------------------------------------------------
# task_review prompt 验收标准节
# ---------------------------------------------------------------------------


def test_task_review_prompt_without_criteria_unchanged():
    prompt = build_task_review_prompt(
        goal="G", implementer_output="out", tdd_snapshot={"mode": "tdd"}
    )
    assert "### 验收标准" not in prompt
    assert "实现是否覆盖任务目标里的全部要求" in prompt


def test_task_review_prompt_with_criteria():
    prompt = build_task_review_prompt(
        goal="G",
        implementer_output="out",
        tdd_snapshot={"mode": "tdd"},
        acceptance_criteria="给出稳定复现步骤",
    )
    assert "### 验收标准" in prompt
    assert "给出稳定复现步骤" in prompt
    assert "实现是否覆盖任务目标与「验收标准」里的全部要求" in prompt


def test_task_review_prompt_blank_criteria_treated_as_absent():
    prompt = build_task_review_prompt(
        goal="G",
        implementer_output="out",
        tdd_snapshot={"mode": "fast"},
        acceptance_criteria="   ",
    )
    assert "### 验收标准" not in prompt


# ---------------------------------------------------------------------------
# _callable_accepts_kwarg 签名探测
# ---------------------------------------------------------------------------


def test_callable_accepts_kwarg_probe():
    async def explicit(goal, acceptance_criteria=None):
        return {"verdict": "pass"}

    async def variadic(**kwargs):
        return {"verdict": "pass"}

    async def narrow(goal):
        return {"verdict": "pass"}

    assert callable_accepts_kwarg(explicit, "acceptance_criteria") is True
    assert callable_accepts_kwarg(variadic, "acceptance_criteria") is True
    assert callable_accepts_kwarg(narrow, "acceptance_criteria") is False
    assert callable_accepts_kwarg(42, "acceptance_criteria") is False


# ---------------------------------------------------------------------------
# session_repo：session_todos 一致性（delete / purge_archived / fork）
# ---------------------------------------------------------------------------


@pytest.fixture()
def _isolated_db(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("SAGE_DB_PATH", str(db_path))
    monkeypatch.setattr(db_mod, "_db", None)
    db = db_mod.get_database()
    db.init_db()
    yield
    monkeypatch.setattr(db_mod, "_db", None)


_TODOS = [
    {"content": "调研", "status": "completed"},
    {"content": "实现", "status": "pending", "depends_on": ["调研"]},
]


@pytest.mark.usefixtures("_isolated_db")
def test_session_delete_cascades_session_todos():
    from backend.data.session_repo import SessionRepository
    from backend.data.session_todo_repo import SessionTodoRepository

    sessions = SessionRepository()
    session = sessions.create(title="待删")
    SessionTodoRepository().upsert(session.id, _TODOS)

    assert sessions.delete(session.id) is True
    assert SessionTodoRepository().get(session.id) is None


@pytest.mark.usefixtures("_isolated_db")
def test_purge_archived_clears_todos_only_for_archived():
    from backend.data.session_repo import SessionRepository
    from backend.data.session_todo_repo import SessionTodoRepository

    sessions = SessionRepository()
    archived = sessions.create(title="归档")
    active = sessions.create(title="活跃")
    todos = SessionTodoRepository()
    todos.upsert(archived.id, _TODOS)
    todos.upsert(active.id, _TODOS)
    sessions.archive(archived.id)

    assert sessions.purge_archived() == 1
    assert todos.get(archived.id) is None
    assert todos.get(active.id) == _TODOS


@pytest.mark.usefixtures("_isolated_db")
def test_fork_session_copies_todos_snapshot():
    from backend.data.session_repo import (
        MessageRepository,
        SessionRepository,
        fork_session,
    )
    from backend.data.session_todo_repo import SessionTodoRepository

    sessions = SessionRepository()
    source = sessions.create(title="源会话")
    todos = SessionTodoRepository()
    todos.upsert(source.id, _TODOS)

    forked = fork_session(sessions, MessageRepository(), source.id)
    assert todos.get(forked.id) == _TODOS
    # 源后续变更不影响已分叉快照
    todos.upsert(source.id, [{"content": "新清单", "status": "pending"}])
    assert todos.get(forked.id) == _TODOS


def test_normalize_plan_acceptance():
    from backend.orchestration.planner import normalize_plan_acceptance

    assert normalize_plan_acceptance("  验收一  ") == "验收一"
    assert normalize_plan_acceptance("   ") is None
    assert normalize_plan_acceptance(None) is None
    assert normalize_plan_acceptance(123) is None
    assert len(normalize_plan_acceptance("x" * 800)) == MAX_ACCEPTANCE_CHARS


def test_callable_accepts_kwarg_rejects_positional_only():
    def _positional_only(acceptance_criteria, /):
        return None

    assert callable_accepts_kwarg(_positional_only, "acceptance_criteria") is False


@pytest.mark.asyncio()
async def test_invoke_task_reviewer_passes_criteria_only_when_supported():
    from backend.orchestration.task_review import invoke_task_reviewer

    seen: dict = {}

    async def reviewer(**kwargs):
        seen.update(kwargs)
        return {"verdict": "pass"}

    result = await invoke_task_reviewer(
        reviewer,
        goal="g",
        implementer_output="out",
        tdd_snapshot={"mode": "tdd"},
        acceptance_report=None,
        acceptance_criteria="验收一",
    )
    assert result == {"verdict": "pass"}
    assert seen["acceptance_criteria"] == "验收一"

    narrow_seen: dict = {}

    async def narrow(goal, implementer_output, tdd_snapshot, acceptance_report):
        narrow_seen.update(
            {
                "goal": goal,
                "implementer_output": implementer_output,
                "tdd_snapshot": tdd_snapshot,
                "acceptance_report": acceptance_report,
            }
        )
        return {"verdict": "pass"}

    await invoke_task_reviewer(
        narrow,
        goal="g",
        implementer_output="out",
        tdd_snapshot={"mode": "tdd"},
        acceptance_report=None,
        acceptance_criteria="验收一",
    )
    assert "acceptance_criteria" not in narrow_seen
    assert narrow_seen["goal"] == "g"
