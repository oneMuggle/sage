"""S9：per-task 时区打通（add / update / 持久化 / CronTrigger）。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from backend.services.scheduler import ValidationError

pytestmark = pytest.mark.unit

try:  # py3.9+，win7 py38 用 backports 兜底
    from zoneinfo import ZoneInfo  # py38-ok except ImportError 兜底 backports.zoneinfo
except ImportError:  # pragma: no cover — py38 compat
    from backports.zoneinfo import ZoneInfo  # type: ignore[no-redef]

SESSION_ID = "sess-tz"


def _require_tz(name: str):
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 — 缺 tzdata 时跳过依赖 IANA 名的用例
        pytest.skip(f"tzdata unavailable for {name}")


def _service(tmp_path):
    from backend.services.scheduler import SchedulerService

    session_repo = MagicMock()
    session_repo.exists.return_value = True
    return SchedulerService(
        store_path=tmp_path / "scheduled_tasks.json",
        message_repo=MagicMock(),
        session_repo=session_repo,
    )


def _add(svc, **overrides):
    kwargs = {
        "name": "daily",
        "task_type": "recurring",
        # minute != 0：避开 S3 整点抖动分支，断言 next_run 的墙钟值。
        "schedule": {"kind": "recurring", "cron": "30 4 * * *"},
        "session_id": SESSION_ID,
        "content": "hello",
    }
    kwargs.update(overrides)
    return svc.add_task(**kwargs)


def test_add_task_stores_timezone_and_computes_next_run_in_tz(tmp_path):
    shanghai = _require_tz("Asia/Shanghai")
    svc = _service(tmp_path)
    task = _add(svc, timezone="Asia/Shanghai")
    assert task.timezone == "Asia/Shanghai"
    assert task.next_run is not None
    local = datetime.fromtimestamp(task.next_run / 1000, shanghai)
    assert (local.hour, local.minute) == (4, 30)


def test_add_task_without_timezone_stays_none(tmp_path):
    svc = _service(tmp_path)
    assert _add(svc).timezone is None


def test_add_task_rejects_invalid_timezone(tmp_path):
    svc = _service(tmp_path)
    with pytest.raises(ValidationError):
        _add(svc, timezone="Mars/Olympus")


def test_update_task_changes_timezone_and_persists(tmp_path):
    svc = _service(tmp_path)
    task = _add(svc)
    updated = svc.update_task(task.id, timezone="UTC")
    assert updated.timezone == "UTC"
    # 磁盘 JSON 往返后仍在
    reloaded = _service(tmp_path)
    assert reloaded.get_task(task.id).timezone == "UTC"


def test_update_task_rejects_invalid_timezone(tmp_path):
    svc = _service(tmp_path)
    task = _add(svc)
    with pytest.raises(ValidationError):
        svc.update_task(task.id, timezone="Not/AZone")


def test_cron_trigger_carries_task_timezone(tmp_path):
    _require_tz("Asia/Shanghai")
    svc = _service(tmp_path)
    task = _add(svc, timezone="Asia/Shanghai")
    job = svc._scheduler.get_job(task.id)
    assert job is not None
    # noqa 说明：datetime.UTC 是 Py 3.11+，本仓需兼容 3.8。
    probe = datetime(
        2026, 12, 8, 12, 0, tzinfo=timezone.utc  # noqa: UP017
    ).astimezone(job.trigger.timezone)
    assert probe.utcoffset() == timedelta(hours=8)
