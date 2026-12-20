"""M3 观察层测试：存储 / 证据 / 演进史 / 失效联动 / triage / 整合器 / 检索接线。"""

from __future__ import annotations

import asyncio
from difflib import SequenceMatcher

import pytest

from backend.data.database import Database
from backend.memory.observation import ObservationStore, is_stale
from backend.memory.observation_consolidation import (
    KIND_ATTACH,
    KIND_CREATE,
    KIND_REFINE,
    ObservationConsolidator,
    triage_fact,
)

pytestmark = pytest.mark.unit

T0 = 1_800_000_000_000


@pytest.fixture()
def db(tmp_db_path):
    d = Database(db_path=tmp_db_path)
    d.init_db()
    yield d
    d.close()


@pytest.fixture()
def store(db):
    return ObservationStore(db)


class TestObservationStore:
    def test_create_and_get(self, store):
        oid = store.create(
            "用户偏好用 ruff 做代码格式化",
            scope="user",
            source_memory_ids=["m1", "m2"],
            source_quotes=[{"memory_id": "m1", "quote": "ruff"}],
            now_ms=T0,
        )
        obs = store.get_by_id(oid)
        assert obs is not None
        assert obs["content"] == "用户偏好用 ruff 做代码格式化"
        assert obs["proof_count"] == 2
        assert obs["source_memory_ids"] == ["m1", "m2"]
        assert obs["source_quotes"][0]["quote"] == "ruff"
        assert obs["title"]  # 确定性推导
        assert obs["invalid_at"] is None
        assert is_stale(obs) is False

    def test_create_empty_content_rejected(self, store):
        with pytest.raises(ValueError, match="不能为空"):
            store.create("   ")

    def test_attach_evidence_marks_stale(self, store):
        oid = store.create("用户偏好用 ruff", source_memory_ids=["m1"], now_ms=T0)
        ok = store.attach_evidence(oid, ["m2"], quotes=[{"q": "x"}], now_ms=T0 + 10)
        assert ok is True
        obs = store.get_by_id(oid)
        assert obs["proof_count"] == 2
        assert obs["source_memory_ids"] == ["m1", "m2"]
        assert obs["updated_at"] == T0  # 文本未整合，updated_at 不动
        assert obs["last_evidence_at"] == T0 + 10
        assert is_stale(obs) is True
        # 重复证据不重复计数
        assert store.attach_evidence(oid, ["m2"], now_ms=T0 + 20) is False
        assert store.get_by_id(oid)["proof_count"] == 2

    def test_refine_keeps_history_and_clears_stale(self, store):
        oid = store.create("用户喜欢 React", source_memory_ids=["m1"], now_ms=T0)
        store.attach_evidence(oid, ["m2"], now_ms=T0 + 10)
        ok = store.refine(
            oid,
            "用户此前使用 React，现已改用 Vue 并停用 React",
            source_memory_ids=["m3"],
            now_ms=T0 + 20,
        )
        assert ok is True
        obs = store.get_by_id(oid)
        assert "Vue" in obs["content"]
        assert obs["proof_count"] == 3
        assert obs["updated_at"] == T0 + 20
        assert is_stale(obs) is False
        history = store.list_history(oid)
        assert history
        assert history[0]["content"] == "用户喜欢 React"

    def test_invalidate_removes_from_active_and_search(self, store):
        oid = store.create("数据库迁移一律走 alembic 脚本", source_memory_ids=["m1"])
        assert store.count() == 1
        assert store.search("alembic")
        assert store.invalidate(oid) is True
        assert store.get_by_id(oid)["invalid_at"] is not None
        assert store.count() == 0
        assert store.search("alembic") == []

    def test_remove_source_memories_recomputes_and_invalidates(self, store):
        oid = store.create("用户偏好简洁回复", source_memory_ids=["m1", "m2"])
        touched = store.remove_source_memories(["m1"])
        assert touched == 1
        obs = store.get_by_id(oid)
        assert obs["proof_count"] == 1
        assert obs["source_memory_ids"] == ["m2"]
        touched = store.remove_source_memories(["m2"])
        assert touched == 1
        obs = store.get_by_id(oid)
        assert obs["invalid_at"] is not None  # 证据清空 → 软失效

    def test_search_and_scope_filter(self, store):
        store.create("数据库迁移使用 alembic", scope="user", source_memory_ids=["m1"])
        store.create(
            "数据库迁移使用 alembic 项目版",
            scope="project",
            project_key="/tmp/proj-a",
            source_memory_ids=["m2"],
        )
        hits = store.search("数据库迁移")
        assert len(hits) == 2
        proj_hits = store.search(
            "数据库迁移", scope="project", project_key="/tmp/proj-a"
        )
        assert len(proj_hits) == 1
        assert proj_hits[0]["scope"] == "project"

    def test_count_stale(self, store):
        oid = store.create("观察 A", source_memory_ids=["m1"], now_ms=T0)
        store.attach_evidence(oid, ["m2"], now_ms=T0 + 5)
        assert store.count_stale() == 1

    def test_search_like_fallback_respects_scope_and_agent(self, store, monkeypatch):
        """LIKE 兜底路径同样应用 scope/project_key/agent 过滤（与 FTS 路径一致）。"""
        import backend.memory.chinese_tokenizer as tokenizer_mod

        monkeypatch.setattr(tokenizer_mod, "tokenize_for_search", lambda q: "")
        store.create(
            "数据库迁移甲", scope="project", project_key="/tmp/p1",
            source_memory_ids=["m1"],
        )
        store.create(
            "数据库迁移乙", scope="project", project_key="/tmp/p2",
            source_memory_ids=["m2"],
        )
        store.create("数据库迁移共享", scope="user", source_memory_ids=["m3"])
        store.create(
            "数据库迁移专家私有", scope="user", agent_id="spec-x",
            source_memory_ids=["m4"],
        )
        p1_hits = store.search(
            "数据库迁移", scope="project", project_key="/tmp/p1"
        )
        assert {h["content"] for h in p1_hits} == {"数据库迁移甲"}
        agent_hits = store.search("数据库迁移", agent_id="primary")
        contents = {h["content"] for h in agent_hits}
        assert "数据库迁移专家私有" not in contents
        assert {
            "数据库迁移甲",
            "数据库迁移乙",
            "数据库迁移共享",
        } <= contents
        shared_only = store.search(
            "数据库迁移", agent_id="primary", include_private=False
        )
        assert shared_only
        assert all(h.get("agent_id") is None for h in shared_only)
        listed = store.list_active(
            10, agent_id="primary", include_private=False
        )
        assert listed
        assert all(h.get("agent_id") is None for h in listed)


class TestTriage:
    def _cands(self):
        return [
            {"id": "obs1", "content": "用户偏好用 ruff 做代码格式化"},
        ]

    def test_no_candidates_creates(self):
        d = triage_fact("用户偏好用 ruff", [])
        assert d.kind == KIND_CREATE

    def test_identical_is_attach(self):
        d = triage_fact("用户偏好用 ruff 做代码格式化", self._cands())
        assert d.kind == KIND_ATTACH
        assert d.observation_id == "obs1"

    def test_close_is_refine(self):
        cand = "用户偏好用 ruff 做代码格式化"
        variant = "用户偏好用 ruff 做代码格式化并且要求中文注释"
        sim = SequenceMatcher(None, cand, variant).ratio()
        assert 0.78 <= sim < 0.97, sim  # 夹具前提
        d = triage_fact(variant, self._cands())
        assert d.kind == KIND_REFINE
        assert d.observation_id == "obs1"

    def test_negation_flip_is_refine_not_attach(self):
        cand = "用户喜欢使用 ruff 格式化代码"
        flipped = "用户不喜欢使用 ruff 格式化代码"
        sim = SequenceMatcher(None, cand, flipped).ratio()
        assert sim >= 0.97, sim  # 夹具前提：字面近重复但否定翻转
        d = triage_fact(flipped, [{"id": "obs1", "content": cand}])
        assert d.kind == KIND_REFINE
        assert d.reason == "negation_flip"

    def test_unrelated_is_create(self):
        d = triage_fact("猫在窗台上睡着了", self._cands())
        assert d.kind == KIND_CREATE


class TestConsolidator:
    def test_create_attach_refine_flow(self, store):
        async def complete(prompt: str) -> str:
            # 伪 LLM：返回保留演进史的改写
            return "用户偏好用 ruff 做代码格式化并要求中文注释（此前未要求注释）"

        cons = ObservationConsolidator(store, complete=complete)
        base = "用户偏好用 ruff 做代码格式化"
        change = "用户偏好用 ruff 做代码格式化并且要求中文注释"
        facts = [
            {"id": "f1", "content": base, "created_at": 1},
            {"id": "f2", "content": base, "created_at": 2},  # 完全重复 → attach
            {"id": "f3", "content": change, "created_at": 3},  # 变更 → refine
        ]
        stats = asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(facts, scope="user")
        )
        assert stats["created"] == 1
        assert stats["attached"] == 1
        assert stats["refined"] == 1
        assert stats["llm_calls"] == 1
        active = store.list_active(10, scope="user")
        assert len(active) == 1
        obs = active[0]
        assert "此前未要求注释" in obs["content"]
        assert obs["proof_count"] == 3
        assert set(obs["source_memory_ids"]) == {"f1", "f2", "f3"}
        history = store.list_history(obs["id"])
        assert history[0]["content"] == base

    def test_refine_without_llm_degrades_to_stale_attach(self, store, monkeypatch):
        # 注入递增时钟：create/attach 若落在同一毫秒，last_evidence_at > updated_at
        # 会偶发为 False（stale 判定是严格大于）——CI 快机上实测翻红过。
        import backend.memory.observation as observation_mod

        clock = {"t": T0}

        def _tick() -> int:
            clock["t"] += 1
            return clock["t"]

        monkeypatch.setattr(observation_mod, "_now_ms", _tick)
        cons = ObservationConsolidator(store, complete=None)
        base = "用户偏好用 ruff 做代码格式化"
        change = "用户偏好用 ruff 做代码格式化并且要求中文注释"
        facts = [
            {"id": "f1", "content": base, "created_at": 1},
            {"id": "f2", "content": change, "created_at": 2},
        ]
        stats = asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(facts, scope="user")
        )
        assert stats["created"] == 1
        assert stats["attached"] == 1
        assert stats["pending_refine"] == 1
        assert stats["refined"] == 0
        obs = store.list_active(10, scope="user")[0]
        assert obs["proof_count"] == 2
        assert is_stale(obs) is True  # 证据已挂，文本待后续 LLM 整合

    def test_already_evidenced_fact_is_skipped(self, store):
        store.create(
            "用户偏好用 ruff 做代码格式化", scope="user", source_memory_ids=["f1"]
        )
        cons = ObservationConsolidator(store, complete=None)
        stats = asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(
                [{"id": "f1", "content": "用户偏好用 ruff 做代码格式化"}],
                scope="user",
            )
        )
        assert stats["skipped"] == 1
        assert stats["attached"] == 0

    def test_ownership_groups_do_not_cross(self, store):
        cons = ObservationConsolidator(store, complete=None)
        text = "项目决定用 alembic 管理数据库迁移"
        asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group([{"id": "u1", "content": text}], scope="user")
        )
        asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(
                [{"id": "p1", "content": text}],
                scope="project",
                project_key="/tmp/proj-a",
            )
        )
        # 两个归属各有独立观察（不跨归属 attach）
        user_obs = store.list_active(10, scope="user")
        proj_obs = store.list_active(
            10, scope="project", project_key="/tmp/proj-a"
        )
        assert len(user_obs) == 1
        assert len(proj_obs) == 1
        assert user_obs[0]["id"] != proj_obs[0]["id"]

    def test_agent_isolation_private_fact_does_not_touch_shared(self, store):
        """专家私有事实不得挂到共享观察上（防止私有证据泄进共享观察）。"""
        cons = ObservationConsolidator(store, complete=None)
        text = "用户偏好用 ruff 做代码格式化"
        # 先建共享观察
        asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group([{"id": "s1", "content": text}], scope="user")
        )
        shared = store.list_active(10, scope="user")[0]
        assert shared["agent_id"] is None
        # 专家私有同文本事实 → 必须新建 spec-x 私有观察，而非 attach 共享观察
        stats = asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(
                [{"id": "p1", "content": text}], scope="user", agent_id="spec-x"
            )
        )
        assert stats["created"] == 1
        assert stats["attached"] == 0
        assert store.get_by_id(shared["id"])["proof_count"] == 1
        agent_obs = [
            o
            for o in store.list_active(10, scope="user")
            if o.get("agent_id") == "spec-x"
        ]
        assert len(agent_obs) == 1

    def test_llm_budget_limits_refine_calls(self, store):
        calls = []

        async def complete(prompt: str) -> str:
            calls.append(prompt)
            return f"改写观察 {len(calls)}"

        cons = ObservationConsolidator(store, complete=complete)
        base = "用户偏好用 ruff 做代码格式化"
        v2 = "用户偏好用 ruff 做代码格式化并且要求中文注释"
        facts = [
            {"id": "f1", "content": base, "created_at": 1},
            {"id": "f2", "content": v2, "created_at": 2},
        ]
        # 预算 0：refine 不调 LLM，退化为 attach+stale（证据不丢）
        stats = asyncio.new_event_loop().run_until_complete(
            cons.consolidate_group(facts, scope="user", llm_budget=0)
        )
        assert stats["llm_calls"] == 0
        assert calls == []
        assert stats["pending_refine"] == 1


class TestReflectionTaskObservationStep:
    def test_reflect_observations_best_effort(self, db, tmp_db_path):
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory
        from backend.scheduler.evolution import MemoryReflectionTask

        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        m1 = manager.memorize(
            "用户偏好用 ruff 做代码格式化", memory_type="episodic", importance=6
        )
        m2 = manager.memorize(
            "用户偏好用 ruff 做代码格式化", memory_type="episodic", importance=6
        )
        rows = [
            {
                "id": m1,
                "content": "用户偏好用 ruff 做代码格式化",
                "created_at": 1,
                "scope": "user",
                "project_key": None,
            },
            {
                "id": m2,
                "content": "用户偏好用 ruff 做代码格式化",
                "created_at": 2,
                "scope": "user",
                "project_key": None,
            },
        ]
        task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
        stats = asyncio.new_event_loop().run_until_complete(
            task._reflect_observations(rows)
        )
        assert stats["observation_created"] == 1
        assert stats["observation_attached"] == 1
        store = ObservationStore(db)
        obs = store.list_active(10)[0]
        assert obs["proof_count"] == 2

    def test_reflect_observations_skips_invalidated_rows(self, db):
        """被去重/LLM 合并失效的行不再进观察（不能把被否定的事实复活）。"""
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory
        from backend.scheduler.evolution import MemoryReflectionTask

        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        m1 = manager.memorize(
            "用户偏好用 ruff 做代码格式化", memory_type="episodic", importance=6
        )
        m2 = manager.memorize(
            "用户不喜欢用 ruff 做代码格式化", memory_type="episodic", importance=6
        )
        manager.episodic.invalidate(m2)  # 已被新事实否定
        rows = [
            {"id": m1, "content": "用户偏好用 ruff 做代码格式化", "created_at": 1,
             "scope": "user", "project_key": None, "agent_id": None},
            {"id": m2, "content": "用户不喜欢用 ruff 做代码格式化", "created_at": 2,
             "scope": "user", "project_key": None, "agent_id": None},
        ]
        task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
        stats = asyncio.new_event_loop().run_until_complete(
            task._reflect_observations(rows)
        )
        assert stats["observation_created"] == 1
        assert stats["observation_attached"] == 0
        obs = ObservationStore(db).list_active(10)[0]
        assert obs["source_memory_ids"] == [m1]  # 不含已失效的 m2

    def test_reflect_observations_never_raises(self, db):
        from backend.scheduler.evolution import MemoryReflectionTask

        task = MemoryReflectionTask(db=db, memory_manager=None, llm_client=None)
        stats = asyncio.new_event_loop().run_until_complete(
            task._reflect_observations([])
        )
        assert stats["observation_created"] == 0
        # 缺 content 的脏行也不抛异常（按空处理）
        stats2 = asyncio.new_event_loop().run_until_complete(
            task._reflect_observations([{"id": "x"}])
        )
        assert stats2["observation_created"] == 0


class TestObservationContextAndAdapter:
    def test_memory_context_format_renders_observations(self):
        from backend.domain.memory import MemoryContext

        ctx = MemoryContext(
            observations=[
                {"content": "用户偏好简洁回答", "proof_count": 3, "stale": False},
                {"content": "项目使用 alembic", "proof_count": 1, "stale": True},
            ]
        )
        text = ctx.format(budget_tokens=1000)
        assert "【综合观察】" in text
        assert "证据×3" in text
        assert "[待整合]" in text
        assert ctx.has_memories is True

    def test_prefer_observations_suppresses_source_facts(
        self, db, monkeypatch
    ):
        """SAGE_PREFER_OBSERVATIONS=1：返回观察时抑制其来源事实的重复命中。"""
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
        mid = manager.memorize(
            "用户偏好用 ruff 做代码格式化", memory_type="episodic", importance=6
        )
        store = ObservationStore(db)
        oid = store.create(
            "用户偏好用 ruff 做代码格式化", source_memory_ids=[mid]
        )
        loop = asyncio.new_event_loop()

        # 缺省关：事实与观察同时返回
        monkeypatch.delenv("SAGE_PREFER_OBSERVATIONS", raising=False)
        ctx_off = loop.run_until_complete(
            adapter.retrieve("ruff 格式化", session_id="s-pref", limit=5)
        )
        assert [o["id"] for o in ctx_off.observations] == [oid]
        off_ids = [it.get("id") for it in (ctx_off.episodic + ctx_off.semantic)]
        assert mid in off_ids

        # 开：来源事实被抑制，观察仍在
        monkeypatch.setenv("SAGE_PREFER_OBSERVATIONS", "1")
        ctx_on = loop.run_until_complete(
            adapter.retrieve("ruff 格式化", session_id="s-pref", limit=5)
        )
        assert [o["id"] for o in ctx_on.observations] == [oid]
        on_ids = [
            it.get("id")
            for it in (ctx_on.episodic + ctx_on.semantic + ctx_on.core)
        ]
        assert mid not in on_ids

    def test_adapter_retrieve_returns_observations(self, db):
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
        store = ObservationStore(db)
        oid = store.create(
            "用户偏好用 ruff 做代码格式化", source_memory_ids=["m1", "m2"]
        )
        ctx = asyncio.new_event_loop().run_until_complete(
            adapter.retrieve("ruff 格式化", session_id="s-obs", limit=5)
        )
        assert [o["id"] for o in ctx.observations] == [oid]
        assert ctx.observations[0]["proof_count"] == 2
        assert ctx.observations[0]["stale"] is False


class TestProofBoost:
    def test_proof_factor_neutral_without_evidence(self):
        from backend.memory.scoring import proof_factor

        assert proof_factor({}) == 0.5
        assert proof_factor({"proof_count": 0}) == 0.5
        assert proof_factor({"proof_count": 1}) == pytest.approx(0.5)
        assert proof_factor({"proof_count": 10}) > 0.5
        assert proof_factor({"proof_count": 10**6}) <= 1.0

    def test_final_score_proof_boost_is_small(self):
        from backend.memory.scoring import final_score

        base = {"rrf_score": 0.02, "importance": 5, "created_at": T0}
        with_proof = dict(base, proof_count=10)
        s0 = final_score(base, now_ms=T0)
        s1 = final_score(with_proof, now_ms=T0)
        assert s1 > s0
        assert s1 <= s0 * 1.06  # α=0.1 → 最大 +5%
