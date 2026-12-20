"""P4 每周反思 + 四因子检索评分回归测试。

覆盖:
- scoring: 四个因子的边界/归一/单位防御 + composite 排序稳定性
- MemoryContext.format 优先 composite_score
- MemoryReflectionTask: 启发式近重复去重（组内、不跨归属）、
  LLM MERGE/INVALIDATE（含非法输出容错与越界序号）、
  无 memory_manager 降级、evolution_log 落盘（"上次反思时间"来源）
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from backend.data.database import Database
from backend.domain.memory import MemoryContext
from backend.memory import scoring
from backend.memory.episodic import EpisodicMemory
from backend.memory.manager import MemoryManager
from backend.memory.scoring import composite_score, rank_by_composite
from backend.memory.semantic import SemanticMemory
from backend.memory.working import WorkingMemory
from backend.scheduler.evolution import EvolutionTaskCancelled, MemoryReflectionTask
from backend.tests.conftest import ensure_session

pytestmark = pytest.mark.unit

PROJ = "/tmp/p4-proj"

# 近重复对（≥0.97, 与 P3 夹具同源思路）
F1 = "用户偏好用 VS Code 编辑代码并且开启了 vim 插件模式"
F2 = "用户偏好用 VS Code 编辑代码并且开启了 vim 插件模式。"
# 同主题但不同表述（交给 LLM 合并, 启发式不动）
F3 = "用户习惯在晚上十点后集中处理邮件"
F4 = "用户觉得深夜回邮件效率最高"
# 无关
F5 = "猫在窗台上睡着了"

NOW_MS = 1_800_000_000_000


@pytest.fixture()
def db(tmp_db_path: str) -> Database:
    d = Database(db_path=tmp_db_path)
    d.init_db()
    for sid in ("s-p4",):
        ensure_session(d, sid)
    return d


@pytest.fixture()
def manager(db: Database) -> MemoryManager:
    return MemoryManager(
        working=WorkingMemory(db=db),
        episodic=EpisodicMemory(db),
        semantic=SemanticMemory(db),
    )


# ============================ 四因子评分 ============================


def test_relevance_factor():
    assert scoring.relevance_factor({}) == 0.5  # 非混合路径 → 中性
    assert scoring.relevance_factor({"rrf_score": scoring.RRF_NORM_MAX}) == pytest.approx(1.0)
    assert scoring.relevance_factor({"rrf_score": scoring.RRF_NORM_MAX * 2}) == 1.0  # 截断
    assert scoring.relevance_factor({"rrf_score": 0.0}) == 0.5


def test_recency_factor_decay_and_unit_defense():
    fresh = {"created_at": NOW_MS, "accessed_at": NOW_MS}
    assert scoring.recency_factor(fresh, now_ms=NOW_MS) == pytest.approx(1.0)
    half = {"created_at": NOW_MS - 30 * 86_400_000}
    assert scoring.recency_factor(half, now_ms=NOW_MS) == pytest.approx(0.5, abs=1e-6)
    # 秒级时间戳（历史脏数据）归一为毫秒后仍按半衰期计算
    sec = {"created_at": int(NOW_MS / 1000) - 30 * 86_400}
    assert scoring.recency_factor(sec, now_ms=NOW_MS) == pytest.approx(0.5, abs=1e-3)
    # accessed_at 更新可救活旧记忆
    revisited = {"created_at": NOW_MS - 365 * 86_400_000, "accessed_at": NOW_MS}
    assert scoring.recency_factor(revisited, now_ms=NOW_MS) == pytest.approx(1.0)
    assert scoring.recency_factor({}, now_ms=NOW_MS) == 0.5


def test_importance_and_confidence_factors():
    assert scoring.importance_factor({"importance": 10}) == pytest.approx(1.0)
    assert scoring.importance_factor({"importance": 1}) == pytest.approx(0.1)
    assert scoring.importance_factor({}) == 0.5  # semantic 行无该列 → 中性
    assert scoring.importance_factor({"importance": "bad"}) == 0.5

    assert scoring.confidence_factor({}) == 0.5
    assert scoring.confidence_factor({"source": "evolution"}) == pytest.approx(0.7)
    assert scoring.confidence_factor({"supersedes_id": "x"}) == pytest.approx(0.6)
    assert scoring.confidence_factor({"access_count": 100}) == pytest.approx(0.7)
    assert (
        scoring.confidence_factor(
            {"source": "evolution", "supersedes_id": "x", "access_count": 10}
        )
        == 1.0
    )  # 截断


def test_composite_score_range_and_ranking():
    old_lowconf = {
        "rrf_score": 0.03,
        "importance": 2,
        "created_at": NOW_MS - 120 * 86_400_000,
    }
    fresh_highconf = {
        "rrf_score": 0.02,  # 相关性略低
        "importance": 9,
        "source": "evolution",
        "supersedes_id": "x",
        "created_at": NOW_MS,
    }
    s_old = composite_score(old_lowconf, now_ms=NOW_MS)
    s_new = composite_score(fresh_highconf, now_ms=NOW_MS)
    assert 0.0 <= s_old <= 1.0
    assert 0.0 <= s_new <= 1.0
    # 四因子的意义：字面略优的陈旧低可信命中应被压过
    assert s_new > s_old


def test_rank_by_composite_marks_and_does_not_mutate():
    a = {"id": "a", "rrf_score": 0.03, "created_at": NOW_MS - 90 * 86_400_000}
    b = {"id": "b", "rrf_score": 0.02, "created_at": NOW_MS, "importance": 9}
    ranked = rank_by_composite([a, b], now_ms=NOW_MS)
    # 2026-12-20 记忆优化 M1（v2 乘性排序，缺省启用）：相关性主导 ——
    # rrf 更高的 a 是名次第一名，±10% 的乘性微调翻不过它。
    assert [r["id"] for r in ranked] == ["a", "b"]
    assert "composite_score" not in a
    assert "composite_score" not in b
    assert ranked[0]["final_score"] > ranked[1]["final_score"]


def test_rank_by_composite_legacy_formula_opt_out(monkeypatch):
    """SAGE_MEMORY_RANK_V2=0 逐位回退旧加性排序（四因子的原意）。"""
    monkeypatch.setenv("SAGE_MEMORY_RANK_V2", "0")
    a = {"id": "a", "rrf_score": 0.03, "created_at": NOW_MS - 90 * 86_400_000}
    b = {"id": "b", "rrf_score": 0.02, "created_at": NOW_MS, "importance": 9}
    ranked = rank_by_composite([a, b], now_ms=NOW_MS)
    assert [r["id"] for r in ranked] == ["b", "a"]
    assert ranked[0]["composite_score"] > ranked[1]["composite_score"]
    assert "final_score" not in ranked[0]


def test_format_prefers_composite_score():
    # importance 高的旧行若 composite 低, 应排在后面
    low_imp = {"content": "A", "importance": 1, "composite_score": 0.9}
    high_imp = {"content": "B", "importance": 9, "composite_score": 0.1}
    ctx = MemoryContext(working=[], episodic=[low_imp, high_imp], semantic=[], core=[])
    text = ctx.format(budget_tokens=1000)
    assert text.index("A") < text.index("B")


# ============================ 每周反思 ============================


def _set_created(db: Database, table: str, mid: str, ts_ms: int) -> None:
    conn = db.get_connection()
    conn.execute(f"UPDATE {table} SET created_at = ? WHERE id = ?", (ts_ms, mid))
    conn.commit()


def _save_epi(
    manager: MemoryManager,
    content: str,
    ts_ms: int = None,
    scope=None,
    project_key=None,
):
    mid = manager.memorize(
        content,
        memory_type="episodic",
        importance=6,
        session_id="s-p4",
        scope=scope,
        project_key=project_key,
    )
    if ts_ms is not None:
        # 控制 created_at 顺序（同毫秒写入排序不稳定）
        _set_created(manager.episodic.db, "memories_episodic", mid, ts_ms)
    return mid


def test_reflection_skips_without_manager(db: Database):
    task = MemoryReflectionTask(db=db, memory_manager=None, llm_client=None)
    stats = task.run()
    assert stats["deduped"] == 0
    row = db.get_connection().execute(
        "SELECT status FROM evolution_log WHERE evolution_type='memory_reflection'"
    ).fetchone()
    assert row["status"] == "skipped"


def test_reflection_heuristic_dedupe_keeps_newest(db: Database, manager: MemoryManager):
    old = _save_epi(manager, F1)
    new = _save_epi(manager, F2)
    _set_created(db, "memories_episodic", old, NOW_MS - 10 * 86_400_000)
    _set_created(db, "memories_episodic", new, NOW_MS)

    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=object())
    # llm_client 非 None 但 chat 会抛 → _chat 降级为 ""，只测启发式路
    stats = task.run()
    assert stats["scanned"] == 2
    assert stats["deduped"] == 1
    # 旧行失效、新行存活
    assert manager.episodic.get_by_id(old)["invalid_at"] is not None
    assert manager.episodic.get_by_id(new)["invalid_at"] is None
    # 记忆级审计日志
    logs = db.get_connection().execute(
        "SELECT operation FROM memories_evolution_log WHERE memory_id = ?", (old,)
    ).fetchall()
    assert [r["operation"] for r in logs] == ["reflect_invalidate"]


def test_reflection_never_crosses_attribution(db: Database, manager: MemoryManager):
    conn = db.get_connection()
    conn.execute(
        "INSERT INTO session_workspace_bindings "
        "(session_id, workspace_path, generation, activated_at, revoked_at) "
        "VALUES (?, ?, 1, 1, NULL)",
        ("s-p4", PROJ),
    )
    conn.commit()
    user_row = _save_epi(manager, F1, scope="user")
    proj_row = _save_epi(manager, F2, scope="project", project_key=PROJ)

    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
    stats = task.run()
    assert stats["deduped"] == 0
    assert manager.episodic.get_by_id(user_row)["invalid_at"] is None
    assert manager.episodic.get_by_id(proj_row)["invalid_at"] is None


class _FakeLLM:
    """LLMPort 风格: chat(messages=[Message]) → 返回预设文本。"""

    def __init__(self, reply: str):
        self.reply = reply
        self.prompts: list = []

    async def chat(self, messages):
        self.prompts.append(messages[-1]["content"] if isinstance(messages[-1], dict) else messages[-1].content)
        return self.reply


class _LLMResponseClient:
    """生产 LLMClient 形态：dict messages → 带 .content/.usage 的对象。"""

    def __init__(self, reply: str):
        self.reply = reply

    async def chat(self, messages):
        assert isinstance(messages[-1], dict)
        return SimpleNamespace(content=self.reply, usage={"total_tokens": 7})


def test_reflection_llm_merge_accepts_llmresponse_dataclass(
    db: Database, manager: MemoryManager
):
    """生产 LLMResponse 没有 .get()；合并仍应真实执行。"""
    m1 = _save_epi(manager, F3)
    m2 = _save_epi(manager, F4)
    base = NOW_MS - 2 * 86_400_000
    _set_created(db, "memories_episodic", m1, base)
    _set_created(db, "memories_episodic", m2, base + 86_400_000)

    task = MemoryReflectionTask(
        db=db,
        memory_manager=manager,
        llm_client=_LLMResponseClient(
            '[{"op":"MERGE","ids":[2,1],"content":"用户习惯深夜集中处理邮件"}]'
        ),
    )
    stats = task.run()

    assert stats["merged"] == 1
    assert manager.episodic.get_by_id(m1)["invalid_at"] is not None
    merged = manager.episodic.search("深夜", limit=10)
    assert len(merged) == 1
    assert merged[0]["content"] == "用户习惯深夜集中处理邮件"


def test_reflection_llm_merge_and_invalidate(db: Database, manager: MemoryManager):
    m1 = _save_epi(manager, F3)
    m2 = _save_epi(manager, F4)
    doomed = _save_epi(manager, F5)
    base = NOW_MS - 3 * 86_400_000
    for i, mid in enumerate((m1, m2, doomed)):
        _set_created(db, "memories_episodic", mid, base + i * 86_400_000)

    # created_at 降序样本: 1=doomed(F5), 2=m2(F4), 3=m1(F3)
    llm = _FakeLLM(
        '```json\n[{"op":"MERGE","ids":[3,2],"content":"用户习惯深夜处理邮件效率最高"},'
        '{"op":"INVALIDATE","id":1,"reason":"与主题无关的偶然记录"},'
        '{"op":"INVALIDATE","id":99,"reason":"越界序号应被忽略"}]\n```'
    )
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=llm)
    stats = task.run()
    assert stats["merged"] == 1
    assert stats["invalidated"] == 1
    for mid in (m1, m2, doomed):
        assert manager.episodic.get_by_id(mid)["invalid_at"] is not None

    survivors = manager.episodic.search("深夜", limit=10)
    assert len(survivors) == 1
    merged_row = survivors[0]
    assert merged_row["supersedes_id"] == m2  # 链到最新成员
    assert merged_row["scope"] == "user"
    assert merged_row["memory_type"] == "reflection"
    assert "效率最高" in merged_row["content"]


def test_reflection_llm_garbage_is_noop(db: Database, manager: MemoryManager):
    _save_epi(manager, F3)
    _save_epi(manager, F4)
    task = MemoryReflectionTask(
        db=db, memory_manager=manager, llm_client=_FakeLLM("我不知道, 这不是 JSON")
    )
    stats = task.run()
    assert stats["merged"] == 0
    assert stats["invalidated"] == 0
    assert manager.episodic.count() == 2
    row = db.get_connection().execute(
        "SELECT status FROM evolution_log WHERE evolution_type='memory_reflection'"
    ).fetchone()
    assert row["status"] == "success"  # 任务本身不因模型输出质量失败


def test_reflection_merges_user_profile_paraphrases(db: Database, manager: MemoryManager):
    """user_profile 的自由文本同义改写由反思任务做类别内 LLM MERGE。"""
    from backend.memory.user_profile import UserProfileStore

    store = UserProfileStore(db)
    store.load()
    old = store.upsert("用户喜欢喝黑咖啡", category="preference", importance=7)
    new = store.upsert("用户偏好无糖美式咖啡", category="preference", importance=6)
    _set_created(db, "user_profile", old, NOW_MS - 1000)
    _set_created(db, "user_profile", new, NOW_MS)
    llm = _FakeLLM(
        json.dumps(
            [{"op": "MERGE", "ids": [1, 2], "content": "用户偏好无糖黑咖啡"}],
            ensure_ascii=False,
        )
    )

    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=llm)
    stats = task.run()

    assert stats["profile_scanned"] == 2
    assert stats["profile_merged"] == 1
    fresh = UserProfileStore(db)
    fresh.load()
    active = fresh.list()
    assert len(active) == 1
    assert active[0]["content"] == "用户偏好无糖黑咖啡"
    logs = db.get_connection().execute(
        "SELECT operation FROM memories_evolution_log "
        "WHERE memory_type = 'user_profile' ORDER BY rowid"
    ).fetchall()
    assert [r["operation"] for r in logs] == ["reflect_merge", "reflect_merge"]


def test_reflection_merges_project_profile_within_project_and_category(
    db: Database, manager: MemoryManager
):
    """项目画像只在同 project_key + 同 category 内做 LLM MERGE。"""
    from backend.memory.project_profile import ProjectProfileStore

    project = "/tmp/p4-project-profile"
    store = ProjectProfileStore(db)
    store.load()
    old = store.add(project, "接口路径全部使用小写短横线", category="convention")
    new = store.add(project, "API 命名采用资源复数形式", category="convention")
    other = store.add(project, "数据库迁移统一使用 alembic", category="decision")
    _set_created(db, "project_profile", old, NOW_MS - 1000)
    _set_created(db, "project_profile", new, NOW_MS)
    llm = _FakeLLM(
        json.dumps(
            [{"op": "MERGE", "ids": [1, 2], "content": "接口路径小写并使用资源复数命名"}],
            ensure_ascii=False,
        )
    )

    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=llm)
    stats = task.run()

    assert stats["project_profile_scanned"] == 3
    assert stats["project_profile_merged"] == 1
    fresh = ProjectProfileStore(db)
    fresh.load()
    active = fresh.list(project)
    assert len(active) == 2
    assert {r["id"] for r in active if r["id"] == other} == {other}
    assert any(
        r["content"] == "接口路径小写并使用资源复数命名" for r in active
    )
    logs = db.get_connection().execute(
        "SELECT operation FROM memories_evolution_log "
        "WHERE memory_type = 'project_profile' ORDER BY rowid"
    ).fetchall()
    assert [r["operation"] for r in logs] == ["reflect_merge", "reflect_merge"]


def test_reflection_last_run_recorded(db: Database, manager: MemoryManager):
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
    task.run()
    ts = db.get_connection().execute(
        "SELECT MAX(created_at) AS t FROM evolution_log "
        "WHERE evolution_type='memory_reflection'"
    ).fetchone()["t"]
    assert ts is not None
    # 秒级时间戳：上次反思时间
    assert abs(ts - time.time()) < 120


def test_reflection_backlog_scans_older_memories_and_advances_cursor(
    db: Database, manager: MemoryManager
):
    """存量记忆不在近 7 天窗口内也能被 backlog 轮转扫到。"""
    now = int(time.time() * 1000)
    ids = []
    for idx, days in enumerate((40, 35, 30)):
        mid = _save_epi(manager, f"历史记忆 {idx} 的唯一内容 {days}")
        _set_created(db, "memories_episodic", mid, now - days * 86_400_000)
        ids.append(mid)

    task = MemoryReflectionTask(
        db=db,
        memory_manager=manager,
        llm_client=None,
        config={"scan_mode": "backlog", "backlog_batch_limit": 2},
    )
    stats = task.run()

    assert stats["recent_scanned"] == 0
    assert stats["backlog_scanned"] == 2
    assert stats["scanned"] == 2

    row = db.get_connection().execute(
        "SELECT metrics_json FROM evolution_log "
        "WHERE evolution_type='memory_reflection' ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    metrics = json.loads(row["metrics_json"])
    cursor = metrics["reflection_backlog_cursor_ms"]
    assert cursor < now - 30 * 86_400_000  # 游标已推进到本轮最早记忆之前

    # 第二轮继续向前扫描剩余的一条旧记忆
    task2 = MemoryReflectionTask(
        db=db,
        memory_manager=manager,
        llm_client=None,
        config={"scan_mode": "backlog", "backlog_batch_limit": 2},
    )
    stats2 = task2.run()
    assert stats2["backlog_scanned"] == 1
    scanned_ids = {
        r["id"]
        for r in db.get_connection().execute(
            "SELECT id FROM memories_episodic WHERE created_at < ?",
            (now - 7 * 86_400_000,),
        ).fetchall()
    }
    assert scanned_ids == set(ids)


def test_candidate_selection_consumes_backlog_contiguously(db: Database, manager: MemoryManager):
    """MAX_PER_RUN 截断后游标只越过实际处理的连续 backlog 前缀。"""
    task = MemoryReflectionTask(
        db=db,
        memory_manager=manager,
        llm_client=None,
        config={"scan_mode": "backlog"},
    )
    task.MAX_PER_RUN = 4
    backlog = [
        {
            "id": f"b{i}",
            "memory_layer": "episodic",
            "created_at": NOW_MS - i * 10,
            "access_count": 0,
        }
        for i in range(10)
    ]
    cursor = NOW_MS + 100

    first, stats, next_cursor = task._select_candidates([], backlog, cursor, "backlog")
    assert [r["id"] for r in first] == ["b0", "b1", "b2", "b3"]
    assert stats["backlog_processed"] == 4
    assert next_cursor == (NOW_MS - 30, "b3")

    second, _stats2, _cursor2 = task._select_candidates(
        [],
        [
            r
            for r in backlog
            if (r["created_at"], r["id"]) < next_cursor
        ],
        next_cursor,
        "backlog",
    )
    # 第二轮从上一轮游标之前继续，未处理的旧行不会被跳过
    assert [r["id"] for r in second] == ["b4", "b5", "b6", "b7"]


def test_candidate_selection_reserves_backlog_budget_when_recent_is_large(
    db: Database, manager: MemoryManager
):
    task = MemoryReflectionTask(
        db=db,
        memory_manager=manager,
        llm_client=None,
        config={"scan_mode": "both"},
    )
    task.MAX_PER_RUN = 4
    recent = [
        {
            "id": f"r{i}",
            "memory_layer": "episodic",
            "created_at": NOW_MS + i,
            "access_count": 100 - i,
        }
        for i in range(10)
    ]
    backlog = [
        {
            "id": f"b{i}",
            "memory_layer": "episodic",
            "created_at": NOW_MS - 100 - i,
            "access_count": 0,
        }
        for i in range(4)
    ]

    selected, stats, _cursor = task._select_candidates(recent, backlog, NOW_MS, "both")

    assert len(selected) == 4
    assert stats["recent_processed"] == 2
    assert stats["backlog_processed"] == 2


def test_candidate_selection_same_millisecond_uses_id_tiebreaker(
    db: Database, manager: MemoryManager
):
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
    task.MAX_PER_RUN = 2
    backlog = [
        {"id": i, "memory_layer": "episodic", "created_at": NOW_MS, "access_count": 0}
        for i in ("c", "b", "a")
    ]

    first, _stats, cursor = task._select_candidates([], backlog, (NOW_MS + 1, None), "backlog")
    assert [r["id"] for r in first] == ["c", "b"]
    assert cursor == (NOW_MS, "b")

    second, _stats2, _cursor2 = task._select_candidates(
        [],
        [r for r in backlog if (r["created_at"], r["id"]) < cursor],
        cursor,
        "backlog",
    )
    assert [r["id"] for r in second] == ["a"]


# ============================ 阶段进度上报 ============================


def test_reflection_reports_phase_progress(db: Database, manager: MemoryManager):
    """阶段序列：collect → group → dedupe → llm(0/N,1/N) → finalize。"""
    m1 = _save_epi(manager, F3)
    m2 = _save_epi(manager, F4)
    base = NOW_MS - 2 * 86_400_000
    _set_created(db, "memories_episodic", m1, base)
    _set_created(db, "memories_episodic", m2, base + 86_400_000)

    events: list = []
    task = MemoryReflectionTask(
        db=db, memory_manager=manager, llm_client=_FakeLLM("[]")
    )
    task.set_progress_reporter(
        lambda phase, label, extra: events.append((phase, label, dict(extra)))
    )
    task.run()

    phases = [e[0] for e in events]
    assert phases == ["collect", "group", "dedupe", "llm", "llm", "finalize"]
    llm_reports = [e for e in events if e[0] == "llm"]
    assert llm_reports[0][2]["llm_total"] == 1
    assert llm_reports[0][2]["llm_done"] == 0
    assert llm_reports[1][2]["llm_done"] == 1


def test_progress_reporter_failure_is_swallowed(db: Database, manager: MemoryManager):
    """上报回调异常是旁路，绝不打断任务。"""

    def _boom(phase, label, extra):  # noqa: ANN001 — 回调签名由执行器注入
        raise RuntimeError("ui gone")

    _save_epi(manager, F5)
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
    task.set_progress_reporter(_boom)
    stats = task.run()
    assert stats["scanned"] == 1  # 任务正常完成，异常被吞掉


# ============================ 协作式取消 ============================


def test_reflection_honours_cancel_request(db: Database, manager: MemoryManager):
    """启动检查点即取消：抛出取消信号，且不写 evolution_log（取消不是失败）。"""
    _save_epi(manager, F1)
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=None)
    task.set_cancel_check(lambda: True)

    with pytest.raises(EvolutionTaskCancelled):
        task.run()

    row = (
        db.get_connection()
        .execute(
            "SELECT status FROM evolution_log WHERE evolution_type='memory_reflection' "
            "ORDER BY rowid DESC LIMIT 1"
        )
        .fetchone()
    )
    assert row is None


def test_reflection_cancels_between_llm_groups(db: Database, manager: MemoryManager):
    """检查点序列：启动 / collect 后 / dedupe 后 / LLM 每组前 —— 任一命中即停。"""
    _save_epi(manager, F3)
    _save_epi(manager, F4)
    task = MemoryReflectionTask(db=db, memory_manager=manager, llm_client=_FakeLLM("[]"))

    calls = {"n": 0}

    def _checker() -> bool:
        calls["n"] += 1
        # 前三次检查放行（start / group 后 / dedupe 后），LLM 组前检查时取消
        return calls["n"] >= 4

    task.set_cancel_check(_checker)

    with pytest.raises(EvolutionTaskCancelled):
        task.run()
    assert calls["n"] >= 4
