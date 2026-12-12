"""深调研任务仓储 + 认领/续跑预算 + 检查点单测（P2-5，2026-12-12）。"""
import json

from backend.wiki.deep_research import ResearchTask
from backend.wiki.research_jobs import (
    MAX_RESEARCH_RESUME_ATTEMPTS,
    ResearchJobRepository,
    finish_research_run,
    mark_research_interrupted,
    prepare_research_run,
    restore_task_state,
    task_to_checkpoint,
)
from backend.wiki.web_search import WebSearchResult


def _init_tmp_db(tmp_path, monkeypatch):
    from backend.data import database as db_mod

    monkeypatch.setenv("SAGE_DB_PATH", str(tmp_path / "research.db"))
    monkeypatch.setattr(db_mod, "_db", None)
    db_mod.get_database().init_db()


def _checkpoint_payload(**overrides):
    payload = {
        "queries": ["q1", "q2"],
        "web_results": [
            {
                "title": "T1",
                "url": "https://a.example/r1",
                "snippet": "摘要",
                "score": 0.9,
            }
        ],
        "synthesis": "# 报告正文",
        "saved_path": "wiki/research.md",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


def test_create_claim_and_single_flight(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    repo = ResearchJobRepository()
    job_id = repo.create("topic", "/proj")
    job = repo.get(job_id)
    assert job is not None
    assert (job.status, job.resume_attempts, job.claim_running) == ("queued", 0, 0)

    assert repo.claim(job_id, "t1") is True
    job = repo.get(job_id)
    assert (job.status, job.resume_attempts, job.claim_running) == ("running", 1, 1)
    # lease 未过期 → 第二方认领失败（单飞）
    assert repo.claim(job_id, "t2") is False

    repo.mark_interrupted(job_id)
    job = repo.get(job_id)
    assert (job.status, job.claim_running) == ("interrupted", 0)
    # interrupted 后再次认领成功（续跑），预算 +1
    assert repo.claim(job_id, "t3") is True
    assert repo.get(job_id).resume_attempts == 2


def test_resume_budget_exhausts_and_new_job_is_created(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    repo = ResearchJobRepository()
    job_id = repo.create("topic", "/proj")
    for _ in range(MAX_RESEARCH_RESUME_ATTEMPTS):
        assert repo.claim(job_id, "t", max_attempts=MAX_RESEARCH_RESUME_ATTEMPTS) is True
        repo.mark_interrupted(job_id)
    # 预算耗尽 → 不再可续跑
    assert repo.find_resumable("topic", "/proj", MAX_RESEARCH_RESUME_ATTEMPTS) is None

    prepared = prepare_research_run("topic", "/proj")
    assert prepared is not None
    job, checkpoint = prepared
    assert job.job_id != job_id
    assert checkpoint is None


def test_prepare_resumes_previous_interrupted_job_with_checkpoint(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    repo = ResearchJobRepository()
    job_id = repo.create("topic", "/proj")
    assert repo.claim(job_id, "t") is True
    repo.save_checkpoint(job_id, _checkpoint_payload())
    repo.mark_interrupted(job_id)

    prepared = prepare_research_run("topic", "/proj")
    assert prepared is not None
    job, checkpoint = prepared
    assert job.job_id == job_id
    assert job.status == "running"
    assert checkpoint is not None
    assert checkpoint["web_results"][0]["url"] == "https://a.example/r1"
    # 首次认领 attempts=1，续跑认领后为 2
    assert repo.get(job_id).resume_attempts == 2


def test_sweep_stale_running_marks_interrupted(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    repo = ResearchJobRepository()
    job_id = repo.create("topic", "/proj")
    assert repo.claim(job_id, "t", lease_seconds=600) is True
    # 手工把 lease 拨到过去，模拟崩溃遗留
    conn = repo.db.get_connection()  # type: ignore[attr-defined]
    conn.execute(
        "UPDATE wiki_research_jobs SET lease_expires_at = ? WHERE job_id = ?",
        ("2000-01-01T00:00:00Z", job_id),
    )
    conn.commit()
    assert repo.sweep_stale_running() == 1
    job = repo.get(job_id)
    assert (job.status, job.claim_running) == ("interrupted", 0)


def test_checkpoint_roundtrip_and_finish(tmp_path, monkeypatch):
    _init_tmp_db(tmp_path, monkeypatch)
    repo = ResearchJobRepository()
    job_id = repo.create("topic", "/proj")

    task = ResearchTask(id=job_id, topic="topic")
    task.queries = ["q1"]
    task.web_results = [
        WebSearchResult(title="T", url="https://a.example", snippet="s", score=0.5)
    ]
    task.synthesis = "# R"
    task.saved_path = "p.md"
    checkpoint_json = task_to_checkpoint(task)

    restored = ResearchTask(id=job_id, topic="topic")
    restore_task_state(restored, json.loads(checkpoint_json))
    assert restored.queries == ["q1"]
    assert restored.web_results[0].url == "https://a.example"
    assert restored.web_results[0].score == 0.5
    assert restored.synthesis == "# R"
    assert restored.saved_path == "p.md"

    # error 收口 → 终态，不可再续跑
    restored.status = "error"
    restored.error = {"code": "x", "message": "boom"}
    finish_research_run(job_id, restored)
    job = repo.get(job_id)
    assert job.status == "error"
    assert json.loads(job.error_json)["message"] == "boom"

    # done 收口 → 终态检查点保留
    job2 = repo.create("topic2", "/proj")
    done = ResearchTask(id=job2, topic="topic2")
    done.status = "done"
    done.synthesis = "ok"
    finish_research_run(job2, done)
    job2_row = repo.get(job2)
    assert job2_row.status == "done"
    assert "ok" in (job2_row.checkpoint_json or "")

    mark_research_interrupted(None)  # no-op 安全
