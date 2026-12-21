"""Unit tests for MemoryAdapter

测试 MemoryAdapter 的三个核心方法:
- retrieve(): 检索记忆
- store(): 存储记忆
- compress(): 压缩工作记忆
"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.adapters.out.memory.adapter import MemoryAdapter
from backend.domain.memory import MemoryContext
from backend.memory import MemoryManager

pytestmark = pytest.mark.unit


@pytest.fixture()
def mock_memory_manager():
    """创建 mock 的 MemoryManager"""
    manager = Mock(spec=MemoryManager)
    manager.working = Mock()
    manager.working.total_tokens = 1000
    manager.working.total_tokens_for = Mock(return_value=1000)
    manager.working.messages = []
    manager.working.get_context = Mock(return_value=[])
    return manager


@pytest.fixture()
def mock_consolidation():
    """创建 mock 的 ConsolidationPipeline"""
    return Mock()


@pytest.fixture()
def adapter(mock_memory_manager, mock_consolidation):
    """创建 MemoryAdapter 实例"""
    adapter = MemoryAdapter(mock_memory_manager)
    adapter.consolidation = mock_consolidation  # 替换为 mock
    return adapter


class TestMemoryAdapterRetrieve:
    """测试 retrieve() 方法"""

    @pytest.mark.asyncio()
    async def test_retrieve_returns_memory_context(self, adapter, mock_memory_manager):
        """测试 retrieve() 返回 MemoryContext"""
        # Arrange: 设置 mock 返回值
        mock_memory_manager.recall.return_value = {
            "working": [{"role": "user", "content": "你好"}],
            "episodic": [{"content": "用户偏好", "summary": "偏好"}],
            "semantic": [{"content": "Python 知识", "summary": "知识"}],
        }

        # Act: 调用 retrieve()
        context = await adapter.retrieve("测试查询", "session-123", limit=5)

        # Assert
        assert isinstance(context, MemoryContext)
        assert len(context.working) == 1
        assert context.working[0]["content"] == "你好"
        # RRF 融合后：episodic + semantic 合并为分层结果
        all_items = context.episodic + context.semantic + context.core
        assert len(all_items) >= 1
        summaries = [item.get("summary") for item in all_items]
        assert "偏好" in summaries or "知识" in summaries

    @pytest.mark.asyncio()
    async def test_retrieve_calls_memory_manager_recall(self, adapter, mock_memory_manager):
        """测试 retrieve() 调用了 MemoryManager.recall() 并透传 session_id"""
        # Arrange
        mock_memory_manager.recall.return_value = {"working": [], "episodic": [], "semantic": []}

        # Act
        await adapter.retrieve("火锅", "session-456", limit=3)

        # Assert
        mock_memory_manager.recall.assert_called_once_with(
            "火锅", limit=3, session_id="session-456", agent_id=None
        )

    @pytest.mark.asyncio()
    async def test_retrieve_handles_empty_results(self, adapter, mock_memory_manager):
        """测试 retrieve() 处理空结果"""
        # Arrange
        mock_memory_manager.recall.return_value = {}

        # Act
        context = await adapter.retrieve("查询", "session-789")

        # Assert
        assert isinstance(context, MemoryContext)
        assert context.working == []
        assert context.episodic == []
        assert context.semantic == []
        assert not context.has_memories


class TestMemoryAdapterStore:
    """测试 store() 方法"""

    @pytest.mark.asyncio()
    async def test_store_calls_memory_manager_memorize(self, adapter, mock_memory_manager):
        """测试 store() 调用了 MemoryManager.memorize()，携带统一分类结果与 session_id"""
        # Arrange
        mock_memory_manager.memorize.return_value = "memory-id-123"

        # Act
        memory_id = await adapter.store(
            content="用户喜欢吃火锅",
            session_id="session-123",
            importance=7,
            tags=["preference", "food"],
        )

        # Assert: importance=7 + 短内容 → classify_memory_type 判定为 episodic
        mock_memory_manager.memorize.assert_called_once_with(
            content="用户喜欢吃火锅",
            memory_type="episodic",
            importance=7,
            tags=["preference", "food"],
            metadata={
                "session_id": "session-123",
                "tags": ["preference", "food"],
                # win7 Task 4 / Gap A — traceability fields always threaded
                "source_turn_id": None,
                "source_message_id": None,
                "memory_category": None,
                # 2026-11-17 记忆详情化：标题随 metadata/kwarg 透传
                "title": None,
            },
            session_id="session-123",
            agent_id=None,
            title=None,
        )
        assert memory_id == "memory-id-123"

    @pytest.mark.asyncio()
    async def test_store_high_importance_classified_semantic(self, adapter, mock_memory_manager):
        """importance>=8 → memory_type='semantic'，向量库按 semantic 落库"""
        # Arrange
        mock_memory_manager.memorize.return_value = "memory-id-sem"
        adapter.vector_store = Mock()

        # Act
        memory_id = await adapter.store(content="重要事实", session_id="session-1", importance=9)

        # Assert
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["memory_type"] == "semantic"
        # PR #366 把 session_id 透传到 vector_store.add,用于按 session 隔离语义/情景向量.
        adapter.vector_store.add.assert_called_once_with(
            "memory-id-sem", "重要事实", memory_type="semantic", session_id="session-1"
        )
        assert memory_id == "memory-id-sem"

    @pytest.mark.asyncio()
    async def test_store_short_low_importance_classified_working(
        self, adapter, mock_memory_manager
    ):
        """短内容 + importance<5 → memory_type='working'，返回合成 id 且不写向量库"""
        # Arrange
        mock_memory_manager.memorize.return_value = "wm:session-1:1"
        adapter.vector_store = Mock()

        # Act
        memory_id = await adapter.store(content="临时", session_id="session-1", importance=2)

        # Assert
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["memory_type"] == "working"
        adapter.vector_store.add.assert_not_called()  # 工作记忆无持久 id，不入向量库
        assert memory_id == "wm:session-1:1"

    @pytest.mark.asyncio()
    async def test_store_returns_empty_string_for_working_memory(
        self, adapter, mock_memory_manager
    ):
        """测试 store() 对于工作记忆返回空字符串"""
        # Arrange: memorize() 返回 None 表示存储到工作记忆
        mock_memory_manager.memorize.return_value = None

        # Act
        memory_id = await adapter.store(content="临时信息", session_id="session-123", importance=3)

        # Assert
        assert memory_id == ""

    @pytest.mark.asyncio()
    async def test_store_uses_default_importance(self, adapter, mock_memory_manager):
        """测试 store() 使用默认的 importance=5"""
        # Arrange
        mock_memory_manager.memorize.return_value = "memory-id-456"

        # Act
        await adapter.store(content="一般信息", session_id="session-123")

        # Assert
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["importance"] == 5

    @pytest.mark.asyncio()
    async def test_store_uses_empty_tags_when_none(self, adapter, mock_memory_manager):
        """测试 store() 当 tags=None 时使用空列表"""
        # Arrange
        mock_memory_manager.memorize.return_value = "memory-id-789"

        # Act
        await adapter.store(content="无标签信息", session_id="session-123", tags=None)

        # Assert
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["metadata"]["tags"] == []


    @pytest.mark.asyncio()
    async def test_store_forwards_traceability_to_memorize(
        self, adapter, mock_memory_manager
    ):
        """Task 4 / Gap A — store() must forward traceability params
        (source_turn_id / source_message_id / memory_category) via the
        metadata dict so the MemoryManager → EpisodicMemory chain picks
        them up when writing the row."""
        # Arrange
        mock_memory_manager.memorize.return_value = "memory-id-trace"

        # Act
        await adapter.store(
            content="用户偏好咖啡",
            session_id="session-1",
            importance=7,
            source_turn_id="turn-7",
            source_message_id="msg-42",
            memory_category="user_pref",
        )

        # Assert
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        meta = call_kwargs["metadata"]
        assert meta["source_turn_id"] == "turn-7"
        assert meta["source_message_id"] == "msg-42"
        assert meta["memory_category"] == "user_pref"

    @pytest.mark.asyncio()
    async def test_store_persists_traceability_to_db(self, tmp_db_path):
        """F3 — end-to-end: storing via the REAL MemoryAdapter → REAL
        MemoryManager → EpisodicMemory must populate the three traceability
        columns in the actual DB (not just a mocked memorize hop)."""
        from backend.data.database import Database
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory

        db = Database(db_path=tmp_db_path)
        db.init_db()
        # win7 sync #290: main 启用 PRAGMA foreign_keys=ON 后,
        # memories_episodic.session_id → sessions(id) 的 FK 被强制,
        # 必须先建 session 再存 memory,否则 INSERT 抛 IntegrityError。
        db.get_connection().execute(
            "INSERT INTO sessions (id, title, created_at, updated_at) "
            "VALUES (?, ?, ?, ?)",
            ("sess-1", "测试会话", 1700000000000, 1700000000000),
        )
        db.get_connection().commit()
        manager = MemoryManager(
            working=WorkingMemory(max_size=10, max_tokens=2000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        real_adapter = MemoryAdapter(manager)
        mid = await real_adapter.store(
            content="用户偏好咖啡",
            session_id="sess-1",
            importance=7,
            source_turn_id="turn-7",
            source_message_id="msg-42",
            memory_category="user_pref",
        )
        assert mid, "store() must return a memory id"

        row = db.get_connection().execute(
            "SELECT source_turn_id, source_message_id, memory_category "
            "FROM memories_episodic WHERE id = ?",
            (mid,),
        ).fetchone()
        assert row is not None, "stored row not found in memories_episodic"
        assert row["source_turn_id"] == "turn-7"
        assert row["source_message_id"] == "msg-42"
        assert row["memory_category"] == "user_pref"


class TestMemoryAdapterCompress:
    """测试 compress() 方法"""

    @pytest.mark.asyncio()
    async def test_compress_when_tokens_exceed_threshold(
        self, adapter, mock_memory_manager, mock_consolidation
    ):
        """测试当指定 session 的 Token 超过阈值时执行压缩"""
        # Arrange: 设置该 session 的 Token 数量为 4000 (> 3000)
        mock_memory_manager.working.total_tokens_for.return_value = 4000

        # Act
        await adapter.compress("session-123")

        # Assert: 按 session 查询 Token，且 consolidation.consolidate() 被调用
        mock_memory_manager.working.total_tokens_for.assert_called_once_with("session-123")
        mock_consolidation.consolidate.assert_called_once_with(
            mock_memory_manager, session_id="session-123"
        )

    @pytest.mark.asyncio()
    async def test_compress_skips_when_tokens_low(
        self, adapter, mock_memory_manager, mock_consolidation
    ):
        """测试当 Token 数量低时跳过压缩"""
        # Arrange: 设置 Token 数量为 1000 (<= 3000)
        mock_memory_manager.working.total_tokens_for.return_value = 1000

        # Act
        await adapter.compress("session-123")

        # Assert: 验证 consolidation.consolidate() 未被调用
        mock_consolidation.consolidate.assert_not_called()

    @pytest.mark.asyncio()
    async def test_compress_at_exact_threshold(
        self, adapter, mock_memory_manager, mock_consolidation
    ):
        """测试 Token 数量等于阈值时不压缩"""
        # Arrange: 设置 Token 数量为 3000 (== 3000)
        mock_memory_manager.working.total_tokens_for.return_value = 3000

        # Act
        await adapter.compress("session-123")

        # Assert: 阈值是 > 3000,所以等于时不压缩
        mock_consolidation.consolidate.assert_not_called()


class TestMemoryContextIntegration:
    """测试 MemoryContext 集成"""

    def test_memory_context_format(self):
        """测试 MemoryContext.format() 方法"""
        # Arrange
        context = MemoryContext(
            working=[
                {"role": "user", "content": "我想吃火锅"},
                {"role": "assistant", "content": "好的,我帮你找火锅店"},
            ],
            episodic=[{"content": "用户喜欢吃火锅", "summary": "饮食偏好"}],
            semantic=[{"content": "海底捞是知名火锅连锁", "summary": "火锅品牌"}],
        )

        # Act
        formatted = context.format()

        # Assert
        assert "【当前对话】" in formatted
        assert "[user]: 我想吃火锅" in formatted
        assert "[assistant]: 好的,我帮你找火锅店" in formatted
        # 新版 format 合并为 【相关记忆】
        assert "【相关记忆】" in formatted
        assert "饮食偏好" in formatted or "火锅" in formatted
        assert "火锅品牌" in formatted or "海底捞" in formatted

    def test_memory_context_has_memories_true(self):
        """测试 MemoryContext.has_memories 为 True"""
        context = MemoryContext(
            working=[{"role": "user", "content": "你好"}], episodic=[], semantic=[]
        )
        assert context.has_memories is True

    def test_memory_context_has_memories_false(self):
        """测试 MemoryContext.has_memories 为 False"""
        context = MemoryContext(working=[], episodic=[], semantic=[])
        assert context.has_memories is False


class TestClassifyConsistency:
    """测试 adapter.store 的分类与模块级 classify_memory_type 完全一致（消除规则漂移）"""

    @pytest.mark.parametrize(
        ("importance", "content", "expected"),
        [
            (9, "短事实", "semantic"),
            (8, "boundary", "semantic"),  # 边界：>=8 → semantic
            (2, "短", "working"),
            (4, "x" * 100, "working"),  # 短 (<200) 且 <5 → working
            (5, "x" * 100, "episodic"),  # 边界：importance==5 不算 working
            (7, "x" * 300, "episodic"),
            (3, "x" * 300, "episodic"),  # 长内容 (>=200) 即使低重要性也不算 episodic
        ],
    )
    @pytest.mark.asyncio()
    async def test_store_classification_matches_module_function(
        self, adapter, mock_memory_manager, importance, content, expected
    ):
        from backend.memory.manager import classify_memory_type

        # Arrange
        mock_memory_manager.memorize.return_value = "mid"

        # Act
        await adapter.store(content=content, session_id="s", importance=importance)

        # Assert: adapter 落库类型 == 模块级统一分类函数
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["memory_type"] == expected
        assert expected == classify_memory_type("auto", importance, content)


class TestMemoryAdapterProfileIntegration:
    """用户画像接入（USER.md 概念）"""

    @pytest.mark.asyncio()
    async def test_retrieve_reserves_core_slots_for_retrieved_facts(
        self, adapter, mock_memory_manager
    ):
        """画像条目不挤掉检索命中的高重要性事实（review MEDIUM #2）。"""
        # 画像库有 6 条（超 core 上限）
        profile = Mock()
        profile.get_core_items.return_value = [
            {"content": f"画像{i}", "category": "preference", "importance": 8} for i in range(6)
        ]
        # 会话级快照：retrieve 有 session_id 时走 get_snapshot_for(session)
        profile.get_snapshot_for.return_value = profile
        adapter.user_profile = profile
        adapter.vector_store = None  # 走纯关键词融合, 简化
        # 检索命中一条高重要性事实
        mock_memory_manager.recall.return_value = {
            "working": [],
            "episodic": [{"content": "检索到的高重要事实", "importance": 9}],
            "semantic": [],
        }

        context = await adapter.retrieve("q", "s", limit=5)
        contents = [c["content"] for c in context.core]
        # 检索事实保留在 core（独立预算, 不被 6 条画像挤掉）
        assert "检索到的高重要事实" in contents
        # 画像最多占 3 槽 + 检索最多 2 槽 = 总上限 5
        assert len(contents) <= 5
        assert sum(1 for c in contents if c.startswith("画像")) <= 3

    @pytest.mark.asyncio()
    async def test_store_profile_writes_to_profile_store(self, adapter):
        """store_profile 委托 UserProfileStore.upsert（带 source/evidence）， 返回画像 ID。"""
        profile = Mock()
        profile.upsert.return_value = "profile-id-1"
        adapter.user_profile = profile

        pid = await adapter.store_profile("用户偏好X", category="preference", importance=7)
        assert pid == "profile-id-1"
        profile.upsert.assert_called_once_with(
            "用户偏好X",
            category="preference",
            importance=7,
            source="per_turn",
            evidence_session_id=None,
        )

    @pytest.mark.asyncio()
    async def test_store_profile_falls_back_when_profile_unavailable(
        self, adapter, mock_memory_manager
    ):
        """画像库不可用 → 降级到通用 store(), 偏好事实不丢（review MEDIUM #4）。"""
        adapter.user_profile = None
        mock_memory_manager.memorize.return_value = "mid"

        pid = await adapter.store_profile(
            "用户偏好X", category="preference", importance=7, session_id="s"
        )
        assert pid == "mid"  # store() 的返回值
        mock_memory_manager.memorize.assert_called_once()
        # store() 把 tags=[category] 放进 metadata
        call_kwargs = mock_memory_manager.memorize.call_args[1]
        assert call_kwargs["metadata"]["tags"] == ["preference"]


def test_recent_fact_contents_includes_user_profile():
    """自动抽取偏好落到 user_profile 后，提取器 known-facts 也必须看得到。"""

    class _EmptyStore:
        def get_recent(self, limit):
            return []

    class _Manager:
        episodic = _EmptyStore()
        semantic = _EmptyStore()

    profile = SimpleNamespace(
        list=lambda: [{"content": "用户偏好简洁回答"}, {"content": "用户目标是发布论文"}]
    )
    adapter = MemoryAdapter(_Manager(), user_profile=profile)

    contents = adapter.recent_fact_contents(limit=4)

    assert "用户偏好简洁回答" in contents
    assert "用户目标是发布论文" in contents


class TestCorePromotionRelevanceGate:
    """M1 遗留修正：v2 相关性主导下 core 提升改为融合排序「相关性前缀门控」。"""

    @staticmethod
    def _two_hot_recall():
        return {
            "working": [],
            "episodic": [
                {"id": "hot1", "content": "高重要事实一", "importance": 9},
                {"id": "hot2", "content": "高重要事实二", "importance": 9},
            ],
            "semantic": [],
        }

    @pytest.mark.asyncio()
    async def test_v2_gate_promotes_leading_run_of_important_hits(
        self, adapter, mock_memory_manager, monkeypatch
    ):
        monkeypatch.delenv("SAGE_MEMORY_RANK_V2", raising=False)
        adapter.user_profile = None
        adapter.vector_store = None
        mock_memory_manager.recall.return_value = self._two_hot_recall()

        context = await adapter.retrieve("q", "s", limit=5)

        # 融合排序头部连续的高重要命中（前缀）可全部提升进 core，顺序保持
        core_ids = [c.get("id") for c in context.core if c.get("id")]
        assert core_ids == ["hot1", "hot2"]
        assert context.episodic == []

    @pytest.mark.asyncio()
    async def test_v2_gate_stops_after_low_importance_hit(
        self, adapter, mock_memory_manager, monkeypatch
    ):
        monkeypatch.delenv("SAGE_MEMORY_RANK_V2", raising=False)
        adapter.user_profile = None
        adapter.vector_store = None
        mock_memory_manager.recall.return_value = {
            "working": [],
            "episodic": [
                {"id": "hot1", "content": "高重要事实一", "importance": 9},
                {"id": "rel", "content": "普通相关事实", "importance": 4},
                {"id": "hot2", "content": "高重要事实二", "importance": 9},
            ],
            "semantic": [],
        }

        context = await adapter.retrieve("q", "s", limit=5)

        # 前缀在遇到低重要命中即停止提升：hot2 不越级进 core
        assert [c.get("id") for c in context.core if c.get("id")] == ["hot1"]
        assert [c.get("id") for c in context.episodic] == ["rel", "hot2"]

    @pytest.mark.asyncio()
    async def test_v2_gate_does_not_promote_weak_relevance_distractor(
        self, adapter, mock_memory_manager, monkeypatch
    ):
        monkeypatch.delenv("SAGE_MEMORY_RANK_V2", raising=False)
        adapter.user_profile = None
        adapter.vector_store = None
        mock_memory_manager.recall.return_value = {
            "working": [],
            "episodic": [
                {"id": "rel", "content": "普通相关事实", "importance": 4},
                {"id": "hot", "content": "高重要干扰项", "importance": 9},
            ],
            "semantic": [],
        }

        context = await adapter.retrieve("q", "s", limit=5)

        assert [c.get("id") for c in context.core if c.get("id")] == []
        assert [c.get("id") for c in context.episodic] == ["rel", "hot"]

    @pytest.mark.asyncio()
    async def test_legacy_still_promotes_any_important_hit(
        self, adapter, mock_memory_manager, monkeypatch
    ):
        monkeypatch.setenv("SAGE_MEMORY_RANK_V2", "0")
        adapter.user_profile = None
        adapter.vector_store = None
        mock_memory_manager.recall.return_value = {
            "working": [],
            "episodic": [
                {"id": "rel", "content": "普通相关事实", "importance": 4},
                {"id": "hot", "content": "高重要干扰项", "importance": 9},
            ],
            "semantic": [],
        }

        context = await adapter.retrieve("q", "s", limit=5)

        # legacy 无门控：任意高重要命中照旧提升进 core
        core_ids = [c.get("id") for c in context.core if c.get("id")]
        assert "hot" in core_ids
