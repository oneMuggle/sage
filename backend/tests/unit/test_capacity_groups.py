# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""容量组（O10）单元测试。

覆盖：

- 组总额准入：组内槽位用尽后拒绝（兄弟组不可借用）；
- 组内子通道预留：``evolution/heavy`` 的预留槽不可被同组兄弟通道占用；
- 全局总预算：所有组槽位之和即全局上限；
- 租约 TTL：过期租约自动回收，槽位释放；
- fail-open：数据库不可用时放行（容量是保护措施，不是业务正确性前提）。
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import pytest

from backend.data.capacity_repository import (
    DENY_GLOBAL_BUDGET,
    DENY_GROUP_EXHAUSTED,
    DENY_LANE_EXHAUSTED,
    CapacityRepository,
)
from backend.domain.capacity import CapacityGroup, CapacityLane
from backend.services.capacity import CapacityCoordinator


def _repo() -> CapacityRepository:
    """基于当前测试库构造仓储（``setup_test_db`` 已建好 v38 表）。"""
    return CapacityRepository()


class TestGroupAdmission:
    def test_group_total_slots_are_admitted_then_exhausted(self) -> None:
        repo = _repo()
        first, denial = repo.acquire(CapacityGroup.OFF_PEAK.value, "", "h1")
        second, denial2 = repo.acquire(CapacityGroup.OFF_PEAK.value, "", "h2")
        third, denial3 = repo.acquire(CapacityGroup.OFF_PEAK.value, "", "h3")

        assert first is not None
        assert denial is None
        assert second is not None
        assert denial2 is None
        assert third is None
        assert denial3 == DENY_GROUP_EXHAUSTED

    def test_sibling_group_cannot_borrow_another_groups_slots(self) -> None:
        """off-peak 用满自己的 2 个槽后，review 组仍然可用（组间互不借用）。"""
        repo = _repo()
        repo.acquire(CapacityGroup.OFF_PEAK.value, "", "h1")
        repo.acquire(CapacityGroup.OFF_PEAK.value, "", "h2")

        review, denial = repo.acquire(CapacityGroup.REVIEW.value, "", "h3")

        assert review is not None
        assert denial is None

    def test_unknown_group_is_denied(self) -> None:
        repo = _repo()
        lease, denial = repo.acquire("no-such-group", "", "h1")

        assert lease is None
        assert denial == DENY_GROUP_EXHAUSTED


class TestLaneReservation:
    def test_reserved_slot_is_not_borrowable_by_sibling_lane(self) -> None:
        """evolution 组总额 2，其中 1 个预留给 heavy；默认通道只能用到共享池 1。"""
        repo = _repo()
        first, denial = repo.acquire(CapacityGroup.EVOLUTION.value, "", "h1")
        second, denial2 = repo.acquire(CapacityGroup.EVOLUTION.value, "", "h2")

        assert first is not None
        assert denial is None
        assert second is None
        assert denial2 == DENY_GROUP_EXHAUSTED

    def test_heavy_lane_may_use_shared_pool_after_own_reservation(self) -> None:
        repo = _repo()
        first, _ = repo.acquire(
            CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value, "h1"
        )
        second, denial = repo.acquire(
            CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value, "h2"
        )
        third, denial3 = repo.acquire(
            CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value, "h3"
        )

        assert first is not None
        assert second is not None
        assert denial is None
        assert third is None
        assert denial3 == DENY_LANE_EXHAUSTED

    def test_lane_and_default_lane_share_the_group_pool(self) -> None:
        """heavy 用自己的预留 1 槽，默认通道再用共享池 1 槽，合计等于组总额。"""
        repo = _repo()
        heavy, _ = repo.acquire(
            CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value, "h1"
        )
        default, denial = repo.acquire(CapacityGroup.EVOLUTION.value, "", "h2")

        assert heavy is not None
        assert default is not None
        assert denial is None

        status = repo.status(CapacityGroup.EVOLUTION.value)
        assert status["in_use"] == 2
        assert status["lane_reservations"] == {CapacityLane.EVOLUTION_HEAVY.value: 1}


class TestGlobalBudget:
    def test_global_budget_caps_total_slots(self) -> None:
        repo = _repo()
        specs = repo.load_specs()
        total = sum(int(spec.get("", 0)) for spec in specs.values())

        acquired = 0
        # evolution 组的 2 个槽：1 个归 heavy 子通道，1 个在组内共享池。
        for group, lane in (
            (CapacityGroup.OFF_PEAK, ""),
            (CapacityGroup.OFF_PEAK, ""),
            (CapacityGroup.EVOLUTION, CapacityLane.EVOLUTION_HEAVY.value),
            (CapacityGroup.EVOLUTION, ""),
            (CapacityGroup.REVIEW, ""),
            (CapacityGroup.MEMORY, ""),
        ):
            lease, denial = repo.acquire(group.value, lane, f"h{acquired}")
            assert lease is not None, (group, lane, denial)
            acquired += 1

        assert acquired == total == 6
        lease, denial = repo.acquire(CapacityGroup.MEMORY.value, "", "overflow")
        assert lease is None
        assert denial == DENY_GLOBAL_BUDGET


class TestLeaseLifecycle:
    def test_release_frees_the_slot(self) -> None:
        repo = _repo()
        lease, _ = repo.acquire(CapacityGroup.MEMORY.value, "", "h1")
        assert lease is not None

        repo.release(str(lease["lease_id"]))
        again, denial = repo.acquire(CapacityGroup.MEMORY.value, "", "h2")

        assert again is not None
        assert denial is None

    def test_expired_lease_is_purged(self) -> None:
        repo = _repo()
        lease, _ = repo.acquire(
            CapacityGroup.MEMORY.value, "", "h1", ttl_seconds=0.0
        )
        assert lease is not None

        again, denial = repo.acquire(CapacityGroup.MEMORY.value, "", "h2")

        assert again is not None
        assert denial is None

    def test_renew_extends_expiry(self) -> None:
        repo = _repo()
        lease, _ = repo.acquire(CapacityGroup.MEMORY.value, "", "h1")
        assert lease is not None

        assert repo.renew(str(lease["lease_id"])) is True
        assert repo.renew("lease-does-not-exist") is False


class _BrokenRepository:
    """所有调用都抛异常的仓储（模拟数据库不可用）。"""

    def acquire(self, *args: Any, **kwargs: Any) -> Tuple[Optional[Dict], Optional[str]]:
        raise RuntimeError("db down")

    def renew(self, *args: Any, **kwargs: Any) -> bool:
        raise RuntimeError("db down")

    def release(self, *args: Any, **kwargs: Any) -> None:
        raise RuntimeError("db down")

    def status(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        raise RuntimeError("db down")

    def can_acquire(self, *args: Any, **kwargs: Any) -> Optional[bool]:
        raise RuntimeError("db down")

    def active_leases(self, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        raise RuntimeError("db down")


class TestFailOpen:
    def test_database_failure_does_not_block_the_task(self) -> None:
        coordinator = CapacityCoordinator(repository=_BrokenRepository())

        lease, denial = coordinator.acquire(CapacityGroup.OFF_PEAK.value)

        assert denial is None
        assert lease is not None
        assert lease.untracked is True

    def test_has_capacity_returns_none_when_db_is_down(self) -> None:
        coordinator = CapacityCoordinator(repository=_BrokenRepository())

        assert coordinator.has_capacity(CapacityGroup.OFF_PEAK.value) is None


class TestCoordinator:
    def test_slot_context_manager_releases_on_exit(self) -> None:
        coordinator = CapacityCoordinator()
        with coordinator.slot(CapacityGroup.REVIEW.value) as (lease, denial):
            assert lease is not None
            assert denial is None
            assert coordinator.has_capacity(CapacityGroup.REVIEW.value) is False

        assert coordinator.has_capacity(CapacityGroup.REVIEW.value) is True

    def test_status_snapshot_exposes_group_and_lane_usage(self) -> None:
        coordinator = CapacityCoordinator()
        lease, _ = coordinator.acquire(
            CapacityGroup.EVOLUTION.value, CapacityLane.EVOLUTION_HEAVY.value
        )
        try:
            status = coordinator.status(CapacityGroup.EVOLUTION.value)
            assert status.reserved_slots == 2
            assert status.in_use == 1
            assert status.lane_reservations == {CapacityLane.EVOLUTION_HEAVY.value: 1}
            assert status.total_budget == 6
        finally:
            coordinator.release(lease)

    def test_release_of_none_is_a_noop(self) -> None:
        coordinator = CapacityCoordinator()
        coordinator.release(None)


if __name__ == "__main__":  # pragma: no cover — 手动调试入口
    pytest.main([__file__, "-v"])
