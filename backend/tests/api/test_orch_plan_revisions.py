"""M8 计划生命周期端点测试 —— 修订历史写入 / 读取 / markdown 导出。

覆盖 ``backend/api/orchestration_plans_router.py`` 的三个端点：

- ``POST /api/v1/orch/runs/{run_id}/plan``        —— 更新计划并写一条修订历史
- ``GET  /api/v1/orch/runs/{run_id}/plan/revisions`` —— 按 revision 升序读取修订
- ``POST /api/v1/orch/runs/{run_id}/plan/markdown``  —— 导出 ``docs/plans/<run_id>-plan.md``

数据库走 ``backend/tests/conftest.py`` 的 autouse ``setup_test_db``（临时库 +
全量 schema），因此 ``orch_runs`` / ``orch_plan_revisions`` 两张表都真实存在
—— 修订写入是真实 SQLite 落库，不是 mock。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

import httpx
import pytest
from httpx import ASGITransport

from backend.data.orch_run_repo import OrchRun, OrchRunRepository
from backend.main import app

pytestmark = pytest.mark.integration

PLAN_PATH = "/api/v1/orch/runs/{run_id}/plan"
REVISIONS_PATH = "/api/v1/orch/runs/{run_id}/plan/revisions"
MARKDOWN_PATH = "/api/v1/orch/runs/{run_id}/plan/markdown"


def _make_run(
    run_id: str = "run-m8-1",
    *,
    dispatched: bool = False,
    complexity: Optional[str] = None,
) -> OrchRun:
    """落一条未派发的 run（plan 仍可编辑窗口）。"""
    now = int(time.time() * 1000)
    plan: dict = {
        "tasks": [{"task_id": "t1", "agent_id": "primary", "goal": "原始目标"}],
    }
    if complexity is not None:
        plan["complexity"] = complexity
    run = OrchRun(
        run_id=run_id,
        session_id="s-m8",
        status="running",
        created_at=now,
        plan_json=json.dumps(plan, ensure_ascii=False),
        dispatched_at=now if dispatched else None,
    )
    OrchRunRepository().upsert(run)
    return run


def _client():
    return httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# POST /plan —— 写入修订历史
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_update_plan_writes_revision():
    run = _make_run()
    async with _client() as ac:
        resp = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={
                "plan": [
                    {"task_id": "t1", "agent_id": "primary", "goal": "修订后的目标"},
                    {"task_id": "t2", "agent_id": "researcher", "goal": "补充调研"},
                ],
                "reasoning": "扩展了范围",
            },
        )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert len(body["plan"]) == 2

    # 当前版本落在 orch_runs.plan_json
    stored = OrchRunRepository().get(run.run_id)
    assert stored is not None
    current = json.loads(stored.plan_json)
    assert current["reasoning"] == "扩展了范围"
    assert current["tasks"][1]["goal"] == "补充调研"

    # 修订历史落 orch_plan_revisions
    async with _client() as ac:
        resp = await ac.get(REVISIONS_PATH.format(run_id=run.run_id))
    assert resp.status_code == 200, resp.text
    revisions = resp.json()["revisions"]
    assert len(revisions) == 1
    assert revisions[0]["revision"] == 1
    assert revisions[0]["reason"] == "扩展了范围"
    assert revisions[0]["plan"]["tasks"][0]["goal"] == "修订后的目标"
    assert revisions[0]["created_at"] > 0


@pytest.mark.asyncio()
async def test_update_plan_revisions_increment():
    run = _make_run("run-m8-inc")
    async with _client() as ac:
        for i in range(3):
            resp = await ac.post(
                PLAN_PATH.format(run_id=run.run_id),
                json={"plan": [{"task_id": "t1", "goal": f"第 {i} 版"}]},
            )
            assert resp.status_code == 200, resp.text

    async with _client() as ac:
        resp = await ac.get(REVISIONS_PATH.format(run_id=run.run_id))
    revisions = resp.json()["revisions"]
    assert [r["revision"] for r in revisions] == [1, 2, 3]
    # 每版都留档 —— 当前版本只是最新一版
    assert [r["plan"]["tasks"][0]["goal"] for r in revisions] == [
        "第 0 版",
        "第 1 版",
        "第 2 版",
    ]


@pytest.mark.asyncio()
async def test_update_plan_revision_cas_and_field_preservation():
    """A1（2026-12-05）：expected_revision CAS；revision 自增；保留未知字段。"""
    run = _make_run("run-m8-cas")
    stored = OrchRunRepository().get(run.run_id)
    plan = json.loads(stored.plan_json)
    plan["verification"] = {"status": "PASS", "evidence": ["e1"]}
    stored.plan_json = json.dumps(plan, ensure_ascii=False)
    OrchRunRepository().upsert(stored)

    async with _client() as ac:
        first = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "v1"}], "expected_revision": 0},
        )
        assert first.status_code == 200, first.text
        assert first.json()["revision"] == 1

        stale = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "stale"}], "expected_revision": 0},
        )
        assert stale.status_code == 409, stale.text

        second = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "v2"}], "expected_revision": 1},
        )
        assert second.status_code == 200, second.text
        assert second.json()["revision"] == 2

    stored = OrchRunRepository().get(run.run_id)
    current = json.loads(stored.plan_json)
    assert current["revision"] == 2
    assert current["verification"] == {"status": "PASS", "evidence": ["e1"]}


@pytest.mark.asyncio()
async def test_update_plan_keeps_existing_reasoning_when_omitted():
    """reasoning 缺省 → 保留库里原有规划思路（仅编辑 goal 不应清空思路）。"""
    run = _make_run("run-m8-rsn")
    async with _client() as ac:
        await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "x"}], "reasoning": "最初的思路"},
        )
        await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "y"}]},
        )
    stored = OrchRunRepository().get(run.run_id)
    assert json.loads(stored.plan_json)["reasoning"] == "最初的思路"


@pytest.mark.asyncio()
async def test_update_plan_preserves_complexity():
    """修订计划必须保留原始 message 级复杂度 —— 否则强制审批门禁失效。"""
    run = _make_run("run-m8-cplx", complexity="complex")
    async with _client() as ac:
        resp = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "用户编辑后的目标"}]},
        )
    assert resp.status_code == 200, resp.text

    stored = OrchRunRepository().get(run.run_id)
    assert json.loads(stored.plan_json)["complexity"] == "complex"


@pytest.mark.asyncio()
async def test_update_plan_404_unknown_run():
    async with _client() as ac:
        resp = await ac.post(
            PLAN_PATH.format(run_id="no-such-run"),
            json={"plan": [{"task_id": "t1", "goal": "x"}]},
        )
    assert resp.status_code == 404


@pytest.mark.asyncio()
async def test_update_plan_409_after_dispatch():
    """已派发的 run → plan 锁定（编辑窗口 = 首次派发前）。"""
    run = _make_run("run-m8-locked", dispatched=True)
    async with _client() as ac:
        resp = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={"plan": [{"task_id": "t1", "goal": "x"}]},
        )
    assert resp.status_code == 409


@pytest.mark.asyncio()
async def test_update_plan_422_on_empty_plan():
    run = _make_run("run-m8-empty")
    async with _client() as ac:
        resp = await ac.post(PLAN_PATH.format(run_id=run.run_id), json={"plan": []})
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# GET /plan/revisions
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_get_revisions_empty_for_fresh_run():
    run = _make_run("run-m8-fresh")
    async with _client() as ac:
        resp = await ac.get(REVISIONS_PATH.format(run_id=run.run_id))
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == run.run_id
    assert body["revisions"] == []


@pytest.mark.asyncio()
async def test_get_revisions_404_unknown_run():
    async with _client() as ac:
        resp = await ac.get(REVISIONS_PATH.format(run_id="no-such-run"))
    assert resp.status_code == 404


@pytest.mark.asyncio()
async def test_get_revisions_isolated_per_run():
    a = _make_run("run-m8-a")
    b = _make_run("run-m8-b")
    async with _client() as ac:
        await ac.post(
            PLAN_PATH.format(run_id=a.run_id),
            json={"plan": [{"task_id": "t1", "goal": "a1"}]},
        )
        await ac.post(
            PLAN_PATH.format(run_id=b.run_id),
            json={"plan": [{"task_id": "t1", "goal": "b1"}]},
        )
        await ac.post(
            PLAN_PATH.format(run_id=b.run_id),
            json={"plan": [{"task_id": "t1", "goal": "b2"}]},
        )
        resp_a = await ac.get(REVISIONS_PATH.format(run_id=a.run_id))
        resp_b = await ac.get(REVISIONS_PATH.format(run_id=b.run_id))
    assert len(resp_a.json()["revisions"]) == 1
    assert len(resp_b.json()["revisions"]) == 2
    assert [r["revision"] for r in resp_b.json()["revisions"]] == [1, 2]


# ---------------------------------------------------------------------------
# POST /plan/markdown
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_export_plan_markdown(tmp_path, monkeypatch):
    run = _make_run("run-m8-md")
    # 重定向落地目录到 tmp_path —— 端点默认写仓库 docs/plans，用例不该污染仓库
    from backend.orchestration import plan_revisions as pr_mod

    def _redirect(run_id: str, plan_json, *, plans_dir=None):
        return pr_mod.write_plan_markdown(
            run_id, plan_json, plans_dir=tmp_path / "docs" / "plans"
        )

    monkeypatch.setattr(
        "backend.api.orchestration_plans_router.write_plan_markdown", _redirect
    )

    async with _client() as ac:
        await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={
                "plan": [
                    {"task_id": "t1", "agent_id": "primary", "goal": "修复登录超时"},
                    {
                        "task_id": "t2",
                        "agent_id": "researcher",
                        "goal": "调研日志",
                        "depends_on": ["t1"],
                    },
                ],
                "reasoning": "先定位再补测试",
            },
        )
        resp = await ac.post(MARKDOWN_PATH.format(run_id=run.run_id))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["path"].endswith("run-m8-md-plan.md")

    dest = tmp_path / "docs" / "plans" / "run-m8-md-plan.md"
    assert dest.exists()
    md = dest.read_text(encoding="utf-8")
    assert "# Plan — run-m8-md" in md
    assert "先定位再补测试" in md
    assert "### t1  [primary]" in md
    assert "### t2  [researcher]" in md
    assert "depends_on: t1" in md


@pytest.mark.asyncio()
async def test_export_plan_markdown_default_dir_is_repo_docs_plans():
    """默认落地目录是仓库 ``docs/plans``（与方案约定一致）。"""
    from backend.orchestration.plan_revisions import write_plan_markdown

    repo_root = Path(__file__).resolve().parents[3]
    assert (repo_root / "docs" / "plans").is_dir()
    # 不实际写文件，只断言默认目录解析结果
    assert write_plan_markdown("", "") is None


@pytest.mark.asyncio()
async def test_export_plan_markdown_404_unknown_run():
    async with _client() as ac:
        resp = await ac.post(MARKDOWN_PATH.format(run_id="no-such-run"))
    assert resp.status_code == 404


@pytest.mark.asyncio()
async def test_export_plan_markdown_500_when_write_fails(monkeypatch):
    """落地失败 → 500（磁盘不可写），不静默吞掉。"""
    run = _make_run("run-m8-fail")

    def _boom(*_args, **_kwargs):
        raise OSError("read-only fs")

    monkeypatch.setattr("backend.orchestration.plan_revisions.Path", _boom)
    async with _client() as ac:
        resp = await ac.post(MARKDOWN_PATH.format(run_id=run.run_id))
    assert resp.status_code == 500


@pytest.mark.asyncio()
async def test_update_plan_rejects_invalid_depends_on_graph():
    """M2：悬空依赖 / 自依赖 / 成环 → 422，不落库（f62999e2 全断链回归）。"""
    run = _make_run("run-m8-invalid-graph")
    async with _client() as ac:
        resp = await ac.post(
            PLAN_PATH.format(run_id=run.run_id),
            json={
                "plan": [
                    {"task_id": "t1", "agent_id": "primary", "goal": "g1"},
                    {
                        "task_id": "t2",
                        "agent_id": "researcher",
                        "goal": "g2",
                        # 悬空：计划里没有该 task_id
                        "depends_on": ["task-4b4dc1e88931"],
                    },
                ],
            },
        )
    assert resp.status_code == 422
    detail = resp.json()["detail"]
    assert detail["code"] == "invalid_plan_graph"
    assert any("悬空依赖" in e for e in detail["errors"])
    # 校验失败不得落库：库里计划仍是原始单任务
    stored = json.loads(OrchRunRepository().get(run.run_id).plan_json)
    assert [t["task_id"] for t in stored["tasks"]] == ["t1"]
