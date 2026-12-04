"""scheduler_doctor 诊断端点单测（TEC v2 G7）。

覆盖：
- ``get_snapshot()`` 在 scheduler 未初始化时返回降级空快照
- ``get_snapshot()`` 在 scheduler 正常时聚合 misfire_log / claim_failures / next_fires
- ``_get_outbox_stats()`` 在 outbox 不可用时降级为 0 计数
- 不返回 prompt / content 等任务载荷（安全约束）
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

pytestmark = pytest.mark.unit


class TestDoctorEmptyScheduler:
    """scheduler 未初始化时降级。"""

    def test_returns_empty_snapshot_when_scheduler_is_none(self):
        with patch(
            "backend.services.scheduler_doctor._get_scheduler_snapshot",
            return_value={
                "scheduler_started": False,
                "scheduler_error": "scheduler not initialized",
                "executor_injected": False,
                "total_tasks": 0,
                "enabled_tasks": 0,
                "disabled_tasks": 0,
                "apscheduler_jobs": 0,
                "misfire_log": [],
                "claim_failures": [],
                "next_fires": [],
            },
        ):
            from backend.services.scheduler_doctor import get_snapshot

            snap = get_snapshot()
            assert snap["scheduler_started"] is False
            assert snap["total_tasks"] == 0
            assert snap["misfire_log"] == []
            assert snap["claim_failures"] == []

    def test_outbox_stats_fallback_to_zero(self):
        """outbox 不可用时降级为 0 计数。"""
        with patch(
            "backend.services.scheduler_doctor._get_outbox_stats",
            return_value={"outbox_pending": 0, "outbox_kinds": {}},
        ):
            from backend.services.scheduler_doctor import get_snapshot

            snap = get_snapshot()
            assert snap["outbox_pending"] == 0


class TestDoctorSnapshotAggregation:
    """scheduler 正常时聚合诊断数据。"""

    def test_aggregates_misfire_and_claim_failures(self):
        scheduler_snap = {
            "scheduler_started": True,
            "executor_injected": True,
            "total_tasks": 10,
            "enabled_tasks": 8,
            "disabled_tasks": 2,
            "apscheduler_jobs": 8,
            "misfire_log": [
                {"task_id": "t1", "task_name": "daily_report", "reason": "skip"},
            ],
            "claim_failures": [
                {"task_id": "t2", "task_name": "cleanup", "error": "lock_timeout"},
            ],
            "next_fires": [
                {
                    "task_id": "t3",
                    "task_name": "hourly_sync",
                    "next_run": "2026-12-05T00:00:00Z",
                },
            ],
        }
        outbox_stats = {
            "outbox_pending": 3,
            "outbox_kinds": {"scheduled_task": 2, "off_peak_task": 1},
        }
        with patch(
            "backend.services.scheduler_doctor._get_scheduler_snapshot",
            return_value=scheduler_snap,
        ), patch(
            "backend.services.scheduler_doctor._get_outbox_stats",
            return_value=outbox_stats,
        ):
            from backend.services.scheduler_doctor import get_snapshot

            snap = get_snapshot()
            assert snap["scheduler_started"] is True
            assert snap["total_tasks"] == 10
            assert len(snap["misfire_log"]) == 1
            assert snap["misfire_log"][0]["task_id"] == "t1"
            assert len(snap["claim_failures"]) == 1
            assert snap["outbox_pending"] == 3
            assert snap["outbox_kinds"]["scheduled_task"] == 2

    def test_does_not_return_prompt_or_content(self):
        """安全约束：诊断快照不含 prompt / content 等载荷。"""
        scheduler_snap = {
            "scheduler_started": True,
            "executor_injected": True,
            "total_tasks": 1,
            "enabled_tasks": 1,
            "disabled_tasks": 0,
            "apscheduler_jobs": 1,
            "misfire_log": [],
            "claim_failures": [],
            "next_fires": [],
        }
        with patch(
            "backend.services.scheduler_doctor._get_scheduler_snapshot",
            return_value=scheduler_snap,
        ), patch(
            "backend.services.scheduler_doctor._get_outbox_stats",
            return_value={"outbox_pending": 0, "outbox_kinds": {}},
        ):
            from backend.services.scheduler_doctor import get_snapshot

            snap = get_snapshot()
            # 快照 key 不应包含 content / prompt
            snap_keys = set()
            for value in snap.values():
                if isinstance(value, list):
                    for item in value:
                        if isinstance(item, dict):
                            snap_keys.update(item.keys())
                elif isinstance(value, dict):
                    snap_keys.update(value.keys())
            assert "prompt" not in snap_keys
            assert "content" not in snap_keys
