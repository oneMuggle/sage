"""M4 测试：实体图谱 / 预写答案页 / adapter 接线 / memory_expand + memory_reflect 工具。"""

from __future__ import annotations

import asyncio

import pytest

from backend.data.database import Database
from backend.memory.entity_graph import EntityGraphStore
from backend.memory.pages import PagesStore

pytestmark = pytest.mark.unit

PROJ = "/tmp/proj-m4"


@pytest.fixture()
def db(tmp_db_path):
    d = Database(db_path=tmp_db_path)
    d.init_db()
    yield d
    d.close()


@pytest.fixture()
def graph(db):
    return EntityGraphStore(db)


@pytest.fixture()
def pages(db):
    return PagesStore(db)


class TestEntityGraph:
    def test_upsert_dedupes_by_canonical_key(self, graph):
        a = graph.upsert_entity("Alembic", scope="user")
        b = graph.upsert_entity("alembic", scope="user")
        c = graph.upsert_entity("  ALEMBIC ", scope="user")
        assert a == b == c
        assert graph.count()["entities"] == 1

    def test_scope_isolated_entities(self, graph):
        a = graph.upsert_entity("Alembic", scope="user")
        b = graph.upsert_entity(
            "Alembic", scope="project", project_key=PROJ
        )
        assert a != b
        assert graph.count()["entities"] == 2

    def test_link_and_query_memories(self, graph):
        graph.link_memory("m1", "episodic", ["Alembic", "SQLite"])
        graph.link_memory("m2", "episodic", ["Alembic"])
        graph.link_memory("m3", "semantic", ["Redis"])
        hits = graph.query_memories("alembic sqlite 迁移")
        assert [h["memory_id"] for h in hits][:2] == ["m1", "m2"]
        # 命中两个实体的 m1 比只命中一个的 m2 分数高（tanh(1.0) > tanh(0.5)）
        assert hits[0]["score"] > hits[1]["score"]
        # 无关实体不命中
        assert graph.query_memories("完全无关的文本") == []
        # 单字符实体不参与子串匹配
        graph.link_memory("m4", "episodic", ["R"])
        assert graph.query_memories("R") == []

    def test_entities_for_memory_and_remove(self, graph):
        graph.link_memory("m1", "episodic", ["Alembic", "SQLite"])
        assert set(graph.entities_for_memory("m1")) == {"Alembic", "SQLite"}
        assert graph.remove_memory_links("m1") == 2
        assert graph.entities_for_memory("m1") == []
        assert graph.query_memories("alembic") == []


class TestPagesStore:
    def test_upsert_idempotent_and_defaults(self, pages):
        p1 = pages.upsert_page("项目约定", "有什么约定？", project_key=PROJ)
        p2 = pages.upsert_page("项目约定", "不同问题也不重建", project_key=PROJ)
        assert p1 == p2
        ids = pages.ensure_default_pages(PROJ)
        assert len(ids) == 3
        # 再调一次幂等
        assert pages.ensure_default_pages(PROJ) == ids
        assert pages.count() == 3

    def test_refresh_no_observations_is_noop(self, pages, db):
        pid = pages.upsert_page("项目约定", project_key=PROJ)
        stats = asyncio.new_event_loop().run_until_complete(pages.refresh(pid))
        assert stats == {"updated": 0, "observations_consumed": 0, "llm_calls": 0}
        assert pages.get_by_id(pid)["content"] == ""

    def test_refresh_with_llm_and_history(self, pages, db):
        from backend.memory.observation import ObservationStore

        obs_store = ObservationStore(db)
        obs_id = obs_store.create(
            "项目约定所有 SQL 变更必须走 alembic 迁移文件",
            scope="project",
            project_key=PROJ,
            source_memory_ids=["m1"],
        )
        pid = pages.upsert_page("项目约定", "有什么约定？", project_key=PROJ)
        calls = []

        async def complete(prompt: str) -> str:
            calls.append(prompt)
            return "- SQL 变更走 alembic 迁移文件"

        stats = asyncio.new_event_loop().run_until_complete(
            pages.refresh(pid, complete=complete)
        )
        assert stats["updated"] == 1
        assert stats["llm_calls"] == 1
        assert stats["observations_consumed"] == 1
        page = pages.get_by_id(pid)
        assert "alembic" in page["content"]
        assert obs_id in page["source_observation_ids"]
        assert page["last_refreshed_at"] is not None
        # delta：无新观察时零 LLM 调用
        stats2 = asyncio.new_event_loop().run_until_complete(
            pages.refresh(pid, complete=complete)
        )
        assert stats2 == {"updated": 0, "observations_consumed": 0, "llm_calls": 0}
        assert len(calls) == 1

    def test_refresh_without_llm_uses_deterministic_fallback(self, pages, db):
        from backend.memory.observation import ObservationStore

        ObservationStore(db).create(
            "项目约定测试用 pytest 跑",
            scope="project",
            project_key=PROJ,
            source_memory_ids=["m1"],
        )
        pid = pages.upsert_page("项目约定", project_key=PROJ)
        stats = asyncio.new_event_loop().run_until_complete(pages.refresh(pid))
        assert stats["updated"] == 1
        assert stats["llm_calls"] == 0
        assert "pytest" in pages.get_by_id(pid)["content"]

    def test_retract_marks_page_for_refresh(self, pages, db):
        from backend.memory.observation import ObservationStore

        obs_id = ObservationStore(db).create(
            "项目条目", scope="project", project_key=PROJ, source_memory_ids=["m1"]
        )
        pid = pages.upsert_page("项目约定", project_key=PROJ)
        asyncio.new_event_loop().run_until_complete(pages.refresh(pid))
        assert pages.get_by_id(pid)["last_refreshed_at"] is not None
        assert pages.retract([obs_id]) == 1
        page = pages.get_by_id(pid)
        assert page["source_observation_ids"] == []
        assert page["last_refreshed_at"] is None

    def test_refresh_picks_revised_source_observation(self, pages, db):
        """已入来源集的观察被 refine 修订后，下一轮 delta 刷新应重吸收。"""
        from backend.memory.observation import ObservationStore

        obs_store = ObservationStore(db)
        oid = obs_store.create(
            "项目约定走 alembic",
            scope="project",
            project_key=PROJ,
            source_memory_ids=["m1"],
            now_ms=1_800_000_000_000,
        )
        pid = pages.upsert_page("项目约定", project_key=PROJ)
        loop = asyncio.new_event_loop()
        stats = loop.run_until_complete(pages.refresh(pid, now_ms=1_800_000_001_000))
        assert stats["updated"] == 1
        obs_store.refine(
            oid,
            "项目约定走 alembic 且迁移需可回滚",
            source_memory_ids=["m2"],
            now_ms=1_800_000_002_000,
        )
        stats2 = loop.run_until_complete(
            pages.refresh(pid, now_ms=1_800_000_003_000)
        )
        assert stats2["updated"] == 1
        assert stats2["observations_consumed"] == 1
        assert "可回滚" in pages.get_by_id(pid)["content"]


class TestAdapterM4Wiring:
    def _build(self, db):
        from backend.adapters.out.memory.adapter import MemoryAdapter
        from backend.memory.embedder import HashEmbedder
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory

        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        adapter = MemoryAdapter(manager, embedder=HashEmbedder(dimensions=256))
        return manager, adapter

    def test_store_links_entities_and_retrieve_expands(self, db):
        from backend.tests.conftest import ensure_session

        ensure_session(db, "s-entity")
        _manager, adapter = self._build(db)
        loop = asyncio.new_event_loop()
        mid = loop.run_until_complete(
            adapter.store(
                "后端存储改用了关系型引擎",
                session_id="s-entity",
                importance=6,
                entities=["PostgreSQL", "Sage"],
            )
        )
        assert mid
        graph = EntityGraphStore(db)
        assert set(graph.entities_for_memory(mid)) == {"PostgreSQL", "Sage"}
        # query 不含正文 token 的任何词，只含实体名 → 只能靠实体图召回
        ctx = loop.run_until_complete(
            adapter.retrieve("PostgreSQL 的情况", session_id="s-entity", limit=5)
        )
        ids = [
            it.get("id")
            for it in (ctx.core + ctx.episodic + ctx.semantic)
            if isinstance(it, dict)
        ]
        assert mid in ids

    def test_project_pages_injected_into_observations(self, db):
        from backend.memory.observation import ObservationStore
        from backend.tests.conftest import ensure_session

        ensure_session(db, "s-pages")
        ensure_session(db, "s-other")
        _manager, adapter = self._build(db)
        conn = db.get_connection()
        conn.execute(
            "INSERT INTO session_workspace_bindings "
            "(session_id, workspace_path, generation, activated_at, revoked_at) "
            "VALUES (?, ?, 1, 1, NULL)",
            ("s-pages", PROJ),
        )
        conn.commit()
        obs_id = ObservationStore(db).create(
            "项目约定走 alembic",
            scope="project",
            project_key=PROJ,
            source_memory_ids=["m1"],
        )
        pages = PagesStore(db)
        pid = pages.upsert_page("项目约定", project_key=PROJ)
        asyncio.new_event_loop().run_until_complete(pages.refresh(pid))
        ctx = asyncio.new_event_loop().run_until_complete(
            adapter.retrieve("数据库", session_id="s-pages", limit=5)
        )
        page_items = [o for o in ctx.observations if o.get("kind") == "page"]
        assert len(page_items) == 1
        assert page_items[0]["id"] == pid
        assert "alembic" in page_items[0]["content"]
        # 未绑定项目的会话不注入页面
        ctx2 = asyncio.new_event_loop().run_until_complete(
            adapter.retrieve("数据库", session_id="s-other", limit=5)
        )
        assert [o for o in ctx2.observations if o.get("kind") == "page"] == []
        assert obs_id  # 观察本身不进 page（不同 kind）


class TestMemoryToolsM4:
    def _context(self):
        from backend.tools.context import (
            ToolExecutionContext,
            reset_tool_context,
            set_tool_context,
        )

        token = set_tool_context(
            ToolExecutionContext(
                session_id="s-tool",
                agent_id="primary",
                stream_id="stream-test",
                binding_generation=0,
                office_doc_scope=frozenset(),
            )
        )
        return token, reset_tool_context

    def test_memory_expand_returns_content_and_source_message(self, db):
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory
        from backend.tests.conftest import ensure_session
        from backend.tools.memory_tool import MemoryExpandTool

        ensure_session(db, "s-tool")
        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        conn = db.get_connection()
        conn.execute(
            "INSERT INTO messages (id, session_id, role, content, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            ("msg-m4", "s-tool", "user", "原始的说法：我更喜欢简洁的回答", 1),
        )
        conn.commit()
        mid = manager.episodic.save(
            "用户偏好简洁回答",
            importance=6,
            session_id="s-tool",
            source_message_id="msg-m4",
        )
        token, reset = self._context()
        try:
            tool = MemoryExpandTool(memory_manager=manager)
            result = tool.execute(memory_id=mid)
        finally:
            reset(token)
        assert result.success is True
        assert result.content["content"] == "用户偏好简洁回答"
        assert result.content["source_message"]["role"] == "user"
        assert "我更喜欢简洁的回答" in result.content["source_message"]["content"]
        # 不存在的 ID 报错
        missing = MemoryExpandTool(memory_manager=manager).execute(memory_id="nope")
        assert missing.success is False

    def test_memory_reflect_returns_layered_evidence(self, db):
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.observation import ObservationStore
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory
        from backend.tests.conftest import ensure_session
        from backend.tools.memory_tool import MemoryReflectTool

        ensure_session(db, "s-tool")
        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        fid = manager.memorize(
            "数据库迁移采用 alembic 管理",
            memory_type="episodic",
            importance=6,
            session_id="s-tool",
        )
        oid = ObservationStore(db).create(
            "数据库迁移统一用 alembic",
            scope="user",
            source_memory_ids=[fid],
        )
        token, reset = self._context()
        try:
            result = MemoryReflectTool(memory_manager=manager).execute(
                query="数据库迁移", limit=5
            )
        finally:
            reset(token)
        assert result.success is True
        payload = result.content
        assert [o["id"] for o in payload["observations"]] == [oid]
        assert payload["observations"][0]["stale"] is False
        assert any(str(f.get("id")) == fid for f in payload["facts"])
        assert oid in payload["citations"]
        assert fid in payload["citations"]

    def test_memory_expand_enforces_scope_and_invalidation(self, db):
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory
        from backend.tests.conftest import ensure_session
        from backend.tools.context import (
            ToolExecutionContext,
            reset_tool_context,
            set_tool_context,
        )
        from backend.tools.memory_tool import MemoryExpandTool

        ensure_session(db, "s-bound")
        ensure_session(db, "s-other")
        conn = db.get_connection()
        conn.execute(
            "INSERT INTO session_workspace_bindings "
            "(session_id, workspace_path, generation, activated_at, revoked_at) "
            "VALUES (?, ?, 1, 1, NULL)",
            ("s-bound", PROJ),
        )
        conn.commit()
        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        mid = manager.episodic.save(
            "项目里的机密约定",
            importance=6,
            session_id="s-bound",
            scope="project",
            project_key=PROJ,
        )

        def _ctx(session_id):
            return set_tool_context(
                ToolExecutionContext(
                    session_id=session_id,
                    agent_id="primary",
                    stream_id="stream-test",
                    binding_generation=0,
                    office_doc_scope=frozenset(),
                )
            )

        tool = MemoryExpandTool(memory_manager=manager)
        token = _ctx("s-other")
        try:
            denied = tool.execute(memory_id=mid)
        finally:
            reset_tool_context(token)
        assert denied.success is False  # 其他项目会话不可见
        token = _ctx("s-bound")
        try:
            allowed = tool.execute(memory_id=mid)
        finally:
            reset_tool_context(token)
        assert allowed.success is True
        # 失效后不可展开（不绕过取代/删除语义）
        manager.episodic.invalidate(mid)
        token = _ctx("s-bound")
        try:
            gone = tool.execute(memory_id=mid)
        finally:
            reset_tool_context(token)
        assert gone.success is False

    def test_memory_tool_types_include_m4_tools(self):
        from backend.tools.memory_tool import (
            MEMORY_TOOL_TYPES,
            MemoryExpandTool,
            MemoryReflectTool,
        )

        assert MemoryExpandTool in MEMORY_TOOL_TYPES
        assert MemoryReflectTool in MEMORY_TOOL_TYPES
