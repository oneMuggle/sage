"""SiteLoginJobs 单元测试：任务生命周期、并发去重、失败回传。"""

from __future__ import annotations

import threading
import time

import pytest

from backend.services.site_login_jobs import (
    FAILED,
    RUNNING,
    SUCCESS,
    SiteLoginJobs,
)

pytestmark = pytest.mark.unit


def _wait_terminal(jobs: SiteLoginJobs, job_id: str, timeout: float = 3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = jobs.get(job_id)
        if job and job["status"] in (SUCCESS, FAILED):
            return job
        time.sleep(0.01)
    raise AssertionError("job did not finish")


def test_job_success_and_result():
    jobs = SiteLoginJobs(runner=lambda url, *a, **k: {"ok": True, "saved_domains": [".cnki.net"]})
    job_id = jobs.start("https://kns.cnki.net/")
    job = _wait_terminal(jobs, job_id)
    assert job["status"] == SUCCESS
    assert job["result"]["saved_domains"] == [".cnki.net"]
    assert job["error"] is None


def test_job_failure_captures_error():
    jobs = SiteLoginJobs(runner=lambda url, *a, **k: {"ok": False, "error": "user cancelled"})
    job = _wait_terminal(jobs, jobs.start("https://example.com/"))
    assert job["status"] == FAILED
    assert job["error"] == "user cancelled"
    assert job["result"] is None


def test_runner_exception_becomes_failed_job():
    def boom(url, *a, **k):
        raise RuntimeError("browser missing")

    jobs = SiteLoginJobs(runner=boom)
    job = _wait_terminal(jobs, jobs.start("https://example.com/"))
    assert job["status"] == FAILED
    assert "browser missing" in job["error"]


def test_duplicate_start_reuses_active_job():
    gate = threading.Event()

    def slow(url, *a, **k):
        gate.wait(timeout=2.0)
        return {"ok": True, "saved_domains": []}

    jobs = SiteLoginJobs(runner=slow)
    first = jobs.start("https://a.example/")
    second = jobs.start("https://a.example/")
    assert first == second
    gate.set()
    assert _wait_terminal(jobs, first)["status"] == SUCCESS


def test_different_url_while_active_is_rejected():
    gate = threading.Event()

    def slow(url, *a, **k):
        gate.wait(timeout=2.0)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=slow)
    jobs.start("https://a.example/")
    with pytest.raises(ValueError, match="login_in_progress"):
        jobs.start("https://b.example/")
    gate.set()


def test_start_rejects_blank_url():
    jobs = SiteLoginJobs(runner=lambda url, *a, **k: {"ok": True})
    with pytest.raises(ValueError, match="url"):
        jobs.start("  ")


def test_get_unknown_job_returns_none():
    jobs = SiteLoginJobs(runner=lambda url, *a, **k: {"ok": True})
    assert jobs.get("nope") is None


def test_status_is_running_while_runner_blocks():
    gate = threading.Event()

    def slow(url, *a, **k):
        gate.wait(timeout=2.0)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=slow)
    job_id = jobs.start("https://a.example/")
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        job = jobs.get(job_id)
        if job and job["status"] == RUNNING:
            break
        time.sleep(0.01)
    assert job["status"] == RUNNING
    gate.set()
    _wait_terminal(jobs, job_id)


# ── P2-3：按登录键并发（acct:<id> / label:<label> / default）─────


def test_job_record_contains_login_key():
    jobs = SiteLoginJobs(runner=lambda url, *a, **k: {"ok": True})
    job = _wait_terminal(
        jobs, jobs.start("https://a.example/", account_label="工作账号")
    )
    assert job["login_key"] == "label:工作账号"


def test_runner_receives_pseudo_owner_for_account():
    seen = {}

    def runner(url, account_id=None, account_label=None, owner=""):
        seen.update(account_id=account_id, owner=owner)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=runner)
    _wait_terminal(jobs, jobs.start("https://a.example/", account_id="acct-a"))
    assert seen["account_id"] == "acct-a"
    assert seen["owner"] == "login-job:acct:acct-a"


def test_runner_receives_default_pseudo_owner():
    seen = {}

    def runner(url, account_id=None, account_label=None, owner=""):
        seen.update(account_id=account_id, owner=owner)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=runner)
    _wait_terminal(jobs, jobs.start("https://a.example/"))
    assert seen["account_id"] is None
    assert seen["owner"] == "login-job:default"


def test_same_key_different_url_is_rejected():
    gate = threading.Event()

    def slow(url, *a, **k):
        gate.wait(timeout=2.0)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=slow)
    jobs.start("https://a.example/", account_id="acct-a")
    with pytest.raises(ValueError, match="login_in_progress"):
        jobs.start("https://b.example/", account_id="acct-a")
    gate.set()


def test_same_key_same_url_reuses_job():
    gate = threading.Event()

    def slow(url, *a, **k):
        gate.wait(timeout=2.0)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=slow)
    first = jobs.start("https://a.example/", account_id="acct-a")
    second = jobs.start("https://a.example/", account_id="acct-a")
    assert first == second
    gate.set()
    assert _wait_terminal(jobs, first)["status"] == SUCCESS


def test_different_keys_run_in_parallel():
    release = threading.Event()
    started = []

    def slow(url, account_id=None, account_label=None, owner=""):
        started.append((url, account_id))
        release.wait(timeout=3.0)
        return {"ok": True}

    jobs = SiteLoginJobs(runner=slow)
    first = jobs.start("https://a.example/", account_id="acct-a")
    second = jobs.start("https://b.example/", account_id="acct-b")
    assert first != second
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and len(started) < 2:
        time.sleep(0.01)
    # 两个不同账号的 runner 同时阻塞 → 确实并行执行，而非排队
    assert len(started) == 2
    release.set()
    assert _wait_terminal(jobs, first)["status"] == SUCCESS
    assert _wait_terminal(jobs, second)["status"] == SUCCESS
