"""M2 时间双维测试：查询时间解析 / 时间邻近度 / 桶铺开 / 存储迁移 / adapter 接线。"""

# ruff: noqa: DTZ001 — 测试用本地时区 naive datetime 构造时间窗期望

from __future__ import annotations

from datetime import datetime

import pytest

from backend.data.database import Database
from backend.memory.temporal_query import (
    bucket_index,
    parse_temporal_window,
    spread_by_buckets,
    temporal_boost,
    temporal_proximity,
)

pytestmark = pytest.mark.unit


def _now_ms(y=2026, m=6, d=15, h=12) -> int:
    return int(datetime(y, m, d, h, 0, 0).timestamp() * 1000)


def _ms(*args) -> int:
    return int(datetime(*args).timestamp() * 1000)


NOW = _now_ms()


class TestParseTemporalWindow:
    def test_explicit_year_month_day(self):
        w = parse_temporal_window("2023年5月3日我们决定了什么", now_ms=NOW)
        assert w is not None
        assert w.start_ms == _ms(2023, 5, 3)
        assert w.end_ms == _ms(2023, 5, 4)

    def test_explicit_iso_date(self):
        w = parse_temporal_window("2023-05-03 的会议纪要", now_ms=NOW)
        assert w is not None
        assert (w.start_ms, w.end_ms) == (_ms(2023, 5, 3), _ms(2023, 5, 4))

    def test_explicit_year_month(self):
        w = parse_temporal_window("2023年5月做了什么", now_ms=NOW)
        assert w is not None
        assert w.start_ms == _ms(2023, 5, 1)
        assert w.end_ms == _ms(2023, 6, 1)

    def test_explicit_year_only(self):
        w = parse_temporal_window("2023年发生了什么", now_ms=NOW)
        assert w is not None
        assert (w.start_ms, w.end_ms) == (_ms(2023, 1, 1), _ms(2024, 1, 1))

    def test_relative_years(self):
        last = parse_temporal_window("去年做了什么", now_ms=NOW)
        assert last is not None
        assert (last.start_ms, last.end_ms) == (_ms(2025, 1, 1), _ms(2026, 1, 1))
        this = parse_temporal_window("今年计划", now_ms=NOW)
        assert this is not None
        assert (this.start_ms, this.end_ms) == (_ms(2026, 1, 1), _ms(2027, 1, 1))
        prev2 = parse_temporal_window("前年的事", now_ms=NOW)
        assert prev2 is not None
        assert (prev2.start_ms, prev2.end_ms) == (_ms(2024, 1, 1), _ms(2025, 1, 1))

    def test_relative_months(self):
        last = parse_temporal_window("上个月聊了什么", now_ms=NOW)
        assert last is not None
        assert (last.start_ms, last.end_ms) == (_ms(2026, 5, 1), _ms(2026, 6, 1))
        cur = parse_temporal_window("这个月的安排", now_ms=NOW)
        assert cur is not None
        assert (cur.start_ms, cur.end_ms) == (_ms(2026, 6, 1), _ms(2026, 7, 1))

    def test_relative_month_year_wrap(self):
        jan = _now_ms(2026, 1, 10)
        last = parse_temporal_window("上个月", now_ms=jan)
        assert last is not None
        assert (last.start_ms, last.end_ms) == (_ms(2025, 12, 1), _ms(2026, 1, 1))

    def test_relative_weeks_monday_based(self):
        # 2026-06-15 是周一；上周 = 06-08(一) ~ 06-15
        last = parse_temporal_window("上周做了什么", now_ms=NOW)
        assert last is not None
        assert (last.start_ms, last.end_ms) == (_ms(2026, 6, 8), _ms(2026, 6, 15))
        this = parse_temporal_window("这周进度", now_ms=NOW)
        assert this is not None
        assert (this.start_ms, this.end_ms) == (_ms(2026, 6, 15), _ms(2026, 6, 22))

    def test_relative_days(self):
        assert parse_temporal_window("昨天的事", now_ms=NOW).start_ms == _ms(2026, 6, 14)
        assert parse_temporal_window("今天的事", now_ms=NOW).start_ms == _ms(2026, 6, 15)
        assert parse_temporal_window("前天的事", now_ms=NOW).start_ms == _ms(2026, 6, 13)

    def test_recent_days(self):
        w = parse_temporal_window("最近7天有哪些进展", now_ms=NOW)
        assert w is not None
        assert w.end_ms >= NOW
        assert w.start_ms == NOW - 7 * 86_400_000
        w2 = parse_temporal_window("最近一个月", now_ms=NOW)
        assert w2 is not None
        assert w2.start_ms == NOW - 30 * 86_400_000

    def test_no_temporal_expression_returns_none(self):
        assert parse_temporal_window("数据库迁移方案是什么", now_ms=NOW) is None
        assert parse_temporal_window("", now_ms=NOW) is None
        assert parse_temporal_window("   ", now_ms=NOW) is None

    def test_extreme_year_does_not_raise(self):
        # 9999年 → 下一年 10000 溢出；契约要求返回 None 而非抛异常
        assert parse_temporal_window("9999年的事", now_ms=NOW) is None

    def test_chinese_numeral_recent_days(self):
        w = parse_temporal_window("最近二十天", now_ms=NOW)
        assert w is not None
        assert w.start_ms == NOW - 20 * 86_400_000
        w2 = parse_temporal_window("最近二十五天", now_ms=NOW)
        assert w2 is not None
        assert w2.start_ms == NOW - 25 * 86_400_000


class TestProximityAndBoost:
    def _window(self):
        return parse_temporal_window("2023年", now_ms=NOW)

    def test_center_is_one_edge_is_zero(self):
        w = self._window()
        center = (w.start_ms + w.end_ms) // 2
        assert temporal_proximity(center, w) == pytest.approx(1.0, abs=1e-3)
        assert temporal_proximity(w.start_ms, w) == pytest.approx(0.0, abs=1e-3)

    def test_outside_or_missing_is_zero(self):
        w = self._window()
        assert temporal_proximity(w.end_ms + 10_000, w) == 0.0
        assert temporal_proximity(None, w) == 0.0

    def test_boost_range_about_ten_percent(self):
        w = self._window()
        center = (w.start_ms + w.end_ms) // 2
        assert temporal_boost(center, w) == pytest.approx(1.1, abs=1e-3)
        assert temporal_boost(w.start_ms, w) == pytest.approx(0.9, abs=1e-3)


class TestBucketSpread:
    def _window(self):
        return parse_temporal_window("2023年", now_ms=NOW)

    def test_bucket_index_in_and_out_of_window(self):
        w = self._window()
        assert bucket_index(w.start_ms, w, buckets=5) == 0
        assert bucket_index(w.end_ms - 1, w, buckets=5) == 4
        assert bucket_index(w.end_ms + 1, w, buckets=5) == -1
        assert bucket_index(None, w, buckets=5) == -1

    def test_spread_takes_best_per_bucket_first(self):
        w = self._window()
        # 同桶（一月）挤了 3 条高分；十二月 1 条低分 —— 铺开后十二月应出现在
        # 一月第 2/3 条之前，覆盖全年而不是聚在年初。
        jan = _ms(2023, 1, 5)
        dec = _ms(2023, 12, 20)
        items = [
            {"id": "jan1", "occurred_at": jan, "final_score": 0.9},
            {"id": "jan2", "occurred_at": jan, "final_score": 0.8},
            {"id": "jan3", "occurred_at": jan, "final_score": 0.7},
            {"id": "dec1", "occurred_at": dec, "final_score": 0.6},
        ]
        ordered = [it["id"] for it in spread_by_buckets(items, w, buckets=5)]
        assert ordered[:2] == ["jan1", "dec1"]
        assert ordered[2:] == ["jan2", "jan3"]

    def test_items_without_occurred_go_last(self):
        w = self._window()
        items = [
            {"id": "no-date", "final_score": 0.99},
            {"id": "in-window", "occurred_at": _ms(2023, 6, 1), "final_score": 0.5},
        ]
        ordered = [it["id"] for it in spread_by_buckets(items, w)]
        assert ordered == ["in-window", "no-date"]


class TestOccurredAtStorage:
    def _db(self, tmp_db_path):
        db = Database(db_path=tmp_db_path)
        db.init_db()
        return db

    def test_migration_adds_columns(self, tmp_db_path):
        db = self._db(tmp_db_path)
        try:
            conn = db.get_connection()
            for table in ("memories_episodic", "memories_semantic"):
                cols = {
                    row["name"]
                    for row in conn.execute(f"PRAGMA table_info({table})")
                }
                assert {"occurred_at", "occurred_precision"} <= cols
        finally:
            db.close()

    def test_episodic_save_roundtrip(self, tmp_db_path):
        from backend.memory.episodic import EpisodicMemory

        db = self._db(tmp_db_path)
        try:
            ep = EpisodicMemory(db)
            ts = _ms(2023, 5, 3)
            mid = ep.save(
                "集市那次发布会很成功",
                importance=6,
                occurred_at=ts,
                occurred_precision="day",
            )
            row = ep.get_by_id(mid)
            assert row is not None
            assert row["occurred_at"] == ts
            assert row["occurred_precision"] == "day"
            # 缺省留 NULL（偏好/未知）
            mid2 = ep.save("用户偏好简洁回答", importance=6)
            row2 = ep.get_by_id(mid2)
            assert row2["occurred_at"] is None
            assert row2["occurred_precision"] is None
            # 非法 precision 归一为 NULL；秒级时间戳归一到毫秒
            mid3 = ep.save(
                "去年秋天的会议",
                importance=5,
                occurred_at=ts // 1000,
                occurred_precision="century",
            )
            row3 = ep.get_by_id(mid3)
            assert row3["occurred_at"] == ts
            assert row3["occurred_precision"] is None
        finally:
            db.close()

    def test_semantic_save_roundtrip(self, tmp_db_path):
        from backend.memory.semantic import SemanticMemory

        db = self._db(tmp_db_path)
        try:
            sm = SemanticMemory(db)
            ts = _ms(2023, 1, 1)
            mid = sm.save(
                "2023 年起项目改用 SQLite", occurred_at=ts, occurred_precision="year"
            )
            row = sm.get_by_id(mid)
            assert row is not None
            assert row["occurred_at"] == ts
            assert row["occurred_precision"] == "year"
        finally:
            db.close()

    def test_manager_memorize_threads_occurred_at(self, tmp_db_path):
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory

        db = self._db(tmp_db_path)
        try:
            manager = MemoryManager(
                working=WorkingMemory(max_size=5, max_tokens=1000),
                episodic=EpisodicMemory(db),
                semantic=SemanticMemory(db),
            )
            ts = _ms(2024, 2, 1)
            mid = manager.memorize(
                "项目组在 2024 年 2 月完成了重构",
                memory_type="episodic",
                importance=6,
                occurred_at=ts,
                occurred_precision="month",
            )
            row = manager.episodic.get_by_id(mid)
            assert row["occurred_at"] == ts
            assert row["occurred_precision"] == "month"
        finally:
            db.close()


class TestExtractorOccurredAt:
    def test_parse_date_strings(self):
        from backend.memory.extractor import _parse_occurred_at

        ms, prec = _parse_occurred_at("2023-05-03", "day")
        assert (ms, prec) == (_ms(2023, 5, 3), "day")
        ms, prec = _parse_occurred_at("2023-05", None)
        assert (ms, prec) == (_ms(2023, 5, 1), "month")
        ms, prec = _parse_occurred_at("2023年", None)
        assert (ms, prec) == (_ms(2023, 1, 1), "year")
        ms, prec = _parse_occurred_at("2023-05-03T09:00:00Z", None)
        assert (ms, prec) == (_ms(2023, 5, 3), "day")

    def test_parse_numeric_and_invalid(self):
        from backend.memory.extractor import _parse_occurred_at

        ts = _ms(2023, 5, 3)
        assert _parse_occurred_at(ts, None) == (ts, "day")
        assert _parse_occurred_at(ts // 1000, "month") == (ts, "month")
        assert _parse_occurred_at(None, None) == (None, None)
        assert _parse_occurred_at("", None) == (None, None)
        assert _parse_occurred_at("不认识的日期", None) == (None, None)
        assert _parse_occurred_at("2023-13-99", None) == (None, None)

    def test_extractor_parses_caused_by(self):
        """M4 后续批次：LLM 输出的 caused_by 短语进 fact dict（null 忽略）。"""
        import asyncio as _asyncio
        import json as _json

        from backend.memory.extractor import MemoryExtractor

        class _FakeLLM:
            async def chat(self, messages=None, **kwargs):
                return _json.dumps(
                    [
                        {
                            "content": "项目改用 ruff 做统一格式化",
                            "importance": 6,
                            "category": "environment",
                            "caused_by": "团队统一了代码风格规范",
                        },
                        {
                            "content": "用户喜欢简洁回答",
                            "importance": 7,
                            "category": "preference",
                            "caused_by": "null",
                        },
                    ],
                    ensure_ascii=False,
                )

        extractor = MemoryExtractor(llm_client=_FakeLLM())
        facts = _asyncio.new_event_loop().run_until_complete(
            extractor.extract(
                user_message=(
                    "我们决定项目改用 ruff 做统一格式化，因为团队统一了代码风格规范，"
                    "另外我更喜欢简洁回答的文档呈现"
                ),
                assistant_message="好的，我记下了这个决定和你的偏好，后续会保持简洁风格的回答方式。",
            )
        )
        assert facts
        assert facts[0]["caused_by"] == "团队统一了代码风格规范"
        assert "caused_by" not in facts[1]


class TestAdapterTemporalRanking:
    """adapter.retrieve：时间查询窗内命中优先（按 occurred_at 重排）。"""

    def _build(self, tmp_db_path):
        from backend.adapters.out.memory.adapter import MemoryAdapter
        from backend.memory.embedder import HashEmbedder
        from backend.memory.episodic import EpisodicMemory
        from backend.memory.manager import MemoryManager
        from backend.memory.semantic import SemanticMemory
        from backend.memory.working import WorkingMemory

        db = Database(db_path=tmp_db_path)
        db.init_db()
        manager = MemoryManager(
            working=WorkingMemory(max_size=5, max_tokens=1000),
            episodic=EpisodicMemory(db),
            semantic=SemanticMemory(db),
        )
        adapter = MemoryAdapter(manager, embedder=HashEmbedder(dimensions=256))
        return db, manager, adapter

    def test_in_window_memory_ranks_first(self, tmp_db_path):
        import asyncio

        db, manager, adapter = self._build(tmp_db_path)
        try:
            last_year_ts = _ms(datetime.now().year - 1, 6, 1)
            this_year_ts = _ms(datetime.now().year, 6, 1)
            # 内容 token 都与"数据库迁移"命中（文本里刻意不出现"去年"）：
            # 纯 BM25 下新写的 m_this_year 排前，时间窗重排应把 m_last_year 翻上来
            m_last_year = manager.memorize(
                "数据库迁移方案在春季敲定，采用 alembic",
                memory_type="episodic",
                importance=5,
                occurred_at=last_year_ts,
                occurred_precision="month",
            )
            m_this_year = manager.memorize(
                "数据库迁移演练在六月完成，过程顺利",
                memory_type="episodic",
                importance=5,
                occurred_at=this_year_ts,
                occurred_precision="month",
            )
            ctx = asyncio.new_event_loop().run_until_complete(
                adapter.retrieve(
                    "去年数据库迁移", session_id="s-temporal", limit=5
                )
            )
            ids = [
                it.get("id")
                for it in (ctx.core + ctx.episodic + ctx.semantic)
                if isinstance(it, dict)
            ]
            assert m_last_year in ids
            assert m_this_year in ids
            assert ids.index(m_last_year) < ids.index(m_this_year)
        finally:
            db.close()
