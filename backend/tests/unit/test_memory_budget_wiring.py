"""记忆预算接线（P2）：预算 → 每类条数；manager 直接解读。"""

from __future__ import annotations

from unittest.mock import MagicMock

from backend.chat.memory_budget import memory_items_for_budget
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
