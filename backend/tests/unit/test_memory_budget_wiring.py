"""记忆预算接线（P2）：预算 → 每类条数；manager 直接解读。"""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.chat.memory_budget import memory_items_for_budget
from backend.chat.token_estimator import estimate_tokens
from backend.data.database import Database
from backend.memory.episodic import EpisodicMemory
from backend.memory.manager import MemoryManager
from backend.memory.semantic import SemanticMemory
from backend.memory.working import WorkingMemory


def test_memory_items_for_budget():
    assert memory_items_for_budget(1600) == (2, 8)
    assert memory_items_for_budget(600) == (1, 3)
    assert memory_items_for_budget(8000) == (13, 40)
    assert memory_items_for_budget(0) == (1, 1)


def test_manager_uses_budget_directly(tmp_db_path):
    db = Database(db_path=tmp_db_path)
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=2000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    manager.episodic.get_recent = MagicMock(return_value=[])
    manager.semantic.search = MagicMock(return_value=[])
    manager.get_context_with_hits(memory_budget_tokens=1600)
    # 1600 token -> 8 条 -> 每类 2 条
    assert manager.episodic.get_recent.call_args.kwargs["limit"] == 2


def test_manager_layered_budget_truncates_and_marks(tmp_db_path):
    """P1-13: 预算 > 0 时各层逐层截断并带标记；无预算保持旧口径。"""
    db = Database(db_path=tmp_db_path)
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=2000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    manager.episodic.get_recent = MagicMock(
        return_value=[
            {"id": f"e{i}", "summary": "记" * 3000, "memory_type": "episodic"}
            for i in range(10)
        ]
    )
    manager.semantic.get_recent = MagicMock(
        return_value=[{"id": f"s{i}", "summary": "忆" * 3000} for i in range(10)]
    )

    text, hits = manager.get_context_with_hits(memory_budget_tokens=600)
    assert "记忆已按预算截断" in text
    # 层预算触发裁剪时 cap_hit 提示按实际注入条数出现
    assert "记忆已按相关度裁剪" in text
    # 预算 600 + 信任前缀/分节头开销
    assert estimate_tokens(text) <= 700
    assert len(hits) <= 10

<<<<<<< HEAD
    # 无预算路径不应用分层截断；单条预览仍受 preview_chars 上限约束
    # （win7 用 prune_for_context 折叠，main 用直接切片，两者都 ≤ 100 字符）。
    legacy_text, legacy_hits = manager.get_context_with_hits()
    assert "记忆已按预算截断" not in legacy_text
    legacy_episodic = [h for h in legacy_hits if h["memory_type"] == "episodic"]
    assert legacy_episodic
    assert len(legacy_episodic[0]["preview"]) <= 100
=======
    # 无预算路径：单条 preview 预算仍为 100 字符，但注入前经 recall_pruner
    # 裁剪（头段保留 + 裁剪标记），不再是无标记硬截断。
    legacy_text, _ = manager.get_context_with_hits()
    assert "记忆已按预算截断" not in legacy_text
    assert "记" * 40 in legacy_text
    assert "已裁剪" in legacy_text
>>>>>>> origin/main


def test_working_and_summary_layers_respect_budget(tmp_db_path):
    """P1-13: working/summary 层同样逐层截断，preview 与注入文本同源。"""
    db = Database(db_path=tmp_db_path)
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=20000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    for _ in range(5):
        manager.working.add(
            "s1", {"role": "user", "content": "w" * 2000}, segment_id=0
        )
    latest = MagicMock()
    latest.content = "摘" * 3000
    latest.id = 7
    manager.summary_store = MagicMock()
    manager.summary_store.get_latest_ready = MagicMock(return_value=latest)
    manager.episodic.get_recent = MagicMock(return_value=[])
    manager.semantic.get_recent = MagicMock(return_value=[])

    text, hits = manager.get_context_with_hits(
        limit=10, session_id="s1", memory_budget_tokens=600
    )
    assert "记忆已按预算截断" in text
    working_hits = [h for h in hits if h["memory_type"] == "working"]
    summary_hits = [h for h in hits if h["memory_type"] == "summary"]
    assert working_hits
    assert summary_hits
    # 有预算时 preview 与注入文本同源（空层回收后预算更大，标记可能被
    # 800 字符 preview 上限截掉，以"预览前缀出现在注入文本中"验证同源）
    assert working_hits[0]["preview"][:80] in text
    assert summary_hits[0]["preview"][:80] in text
    assert "记忆已按预算截断" in text


def test_empty_layers_reclaim_budget_for_episodic(tmp_db_path):
    """P1: working/summary 为空时，其额度回收给 episodic（同预算容纳更多条目）。"""
    db = Database(db_path=tmp_db_path)
    db.init_db()
    manager = MemoryManager(
        working=WorkingMemory(max_size=10, max_tokens=2000),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )
    manager.episodic.get_recent = MagicMock(
        return_value=[
            {"id": f"e{i}", "summary": "记" * 60, "memory_type": "episodic"}
            for i in range(3)
        ]
    )
    manager.semantic.get_recent = MagicMock(return_value=[])

    _text, hits = manager.get_context_with_hits(memory_budget_tokens=100)
    episodic_hits = [h for h in hits if h["memory_type"] == "episodic"]
    # 旧固定占比下 episodic 仅 15 token（只够一条截断）；回收后 100 token 至少容纳 2 条
    assert len(episodic_hits) >= 2
