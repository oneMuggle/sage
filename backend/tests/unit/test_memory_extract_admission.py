"""Task 6: 抽取写入准入——同批去重 / 单轮上限 / 会话日配额。"""
from __future__ import annotations

import asyncio

from backend.application.services.chat_service import extract_and_store_memory


class _FakeExtractor:
    def __init__(self, facts):
        self.facts = facts

    async def extract(self, **kwargs):
        return list(self.facts)


class _FakePort:
    def __init__(self, existing_today: int = 0) -> None:
        self.stored = []
        self._existing_today = existing_today

    async def store(
        self,
        content,
        session_id,
        importance=5,
        tags=None,
        source_turn_id=None,
        source_message_id=None,
        memory_category=None,
        agent_id=None,
        title=None,
    ):
        self.stored.append(content)
        return "id-%d" % len(self.stored)

    def count_auto_memories_since(self, session_id, since_ms):
        return self._existing_today


def _fact(content, importance=5, category="preference"):
    return {"content": content, "importance": importance, "category": category}


def test_within_batch_duplicates_are_skipped() -> None:
    port = _FakePort()
    extractor = _FakeExtractor(
        [
            _fact("用户偏好使用中文撰写技术文档"),
            _fact("用户偏好使用中文撰写技术文档"),
            _fact("用户喜欢简洁的回答"),
        ]
    )
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 2
    assert port.stored == ["用户偏好使用中文撰写技术文档", "用户喜欢简洁的回答"]


def test_turn_cap_limits_facts() -> None:
    port = _FakePort()
    extractor = _FakeExtractor(
        [_fact("事实%d" % i, importance=5) for i in range(20)]
    )
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 8
    assert len(port.stored) == 8


def test_quota_clamps_to_remaining_slots() -> None:
    """39/40 时本轮只允许再写 1 条，而不是整批 8 条。"""
    port = _FakePort(existing_today=39)
    extractor = _FakeExtractor(
        [_fact("事实%d" % i, importance=5) for i in range(5)]
    )
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 1
    assert len(port.stored) == 1


def test_near_identical_values_are_not_deduped() -> None:
    """仅差版本号/路径的长事实不能被批内去重误删。"""
    port = _FakePort()
    extractor = _FakeExtractor(
        [_fact("项目部署在 /opt/sage-v1 目录"), _fact("项目部署在 /opt/sage-v2 目录")]
    )
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 2
    assert len(port.stored) == 2


def test_daily_quota_blocks_writes() -> None:
    port = _FakePort(existing_today=40)
    extractor = _FakeExtractor([_fact("用户偏好深色主题")])
    stored = asyncio.run(
        extract_and_store_memory(port, extractor, "u", "a", "s1", True)
    )
    assert stored == 0
    assert port.stored == []
