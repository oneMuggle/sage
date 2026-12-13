"""scout_deep 接线：取消中断收口 + 并发跳过（P2-5，2026-12-12）。"""
import asyncio
from types import SimpleNamespace

import pytest

import backend.orchestration.scout_deep as sd
from backend.wiki import research_jobs as rj


def _init_tmp_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "research.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _patch_llm(monkeypatch):
    monkeypatch.setattr(
        sd,
        "load_llm_config_from_settings",
        lambda: {"base_url": "u", "api_key": "k", "model": "m"},
    )

    async def llm_call(messages, temperature: float = 0.0) -> str:
        return "x"

    monkeypatch.setattr(
        sd, "make_llm_context", lambda **kw: SimpleNamespace(llm_call=llm_call)
    )


@pytest.mark.asyncio()
async def test_cancelled_marks_job_interrupted(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    _patch_llm(monkeypatch)

    async def cancelled(**kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(sd, "deep_research", cancelled)

    with pytest.raises(asyncio.CancelledError):
        await sd.research("主题", tmp_path)

    repo = rj.ResearchJobRepository()
    row = repo.db.get_connection().execute(
        "SELECT status, claim_running FROM wiki_research_jobs"
    ).fetchone()
    # 超时/取消 → interrupted，检查点保留可续跑
    assert row is not None
    assert (row["status"], row["claim_running"]) == ("interrupted", 0)


@pytest.mark.asyncio()
async def test_busy_skips_without_running(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    _patch_llm(monkeypatch)

    def busy(*args, **kwargs):
        raise rj.ResearchJobBusyError("busy")

    monkeypatch.setattr(sd, "prepare_research_run", busy)

    async def boom(**kwargs):
        raise AssertionError("deep_research must be skipped when busy")

    monkeypatch.setattr(sd, "deep_research", boom)

    report = await sd.research("主题", tmp_path)
    # 并发持有 → 空报告降级，不重复执行（不烧 token）
    assert report.confidence == 0
