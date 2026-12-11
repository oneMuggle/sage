"""压缩前记忆落盘（memory flush，P2-D）单元测试。

覆盖：
- 摘要小节解析（``## <小节>`` 切分、多行内容、「上次摘要」跳过）；
- 结构化小节 → 记忆条目的构建（顺序、占位跳过、跨节去重、单条截断、
  凭证脱敏、条数上限）；
- 写入层门控（enabled / autoMemory / 扫描阻断）、metadata 契约、
  异常吞掉（fail-open）。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from backend.chat.compaction_memory_flush import (
    MAX_FACT_CHARS,
    MAX_FACTS,
    build_flush_facts,
    flush_compaction_summary,
    parse_summary_sections,
)

SUMMARY = (
    "## 目标\n做X\n"
    "## 决策\n采用方案A\n"
    "## 涉及文件与代码\nbackend/a.py\n"
    "## 错误与修复\n无\n"
    "## 关键事实\n阈值是 435\n"
    "## 待办事项\n无\n"
    "## 当前状态与下一步\n继续"
)


class _FakeManager:
    def __init__(self, op: str = "add", error: Exception = None) -> None:
        self.calls = []
        self._op = op
        self._error = error

    def memorize_with_conflict_check(self, **kwargs):
        if self._error is not None:
            raise self._error
        self.calls.append(kwargs)
        return (f"mid-{len(self.calls)}", self._op)


@pytest.fixture(autouse=True)
def _stub_gates(monkeypatch):
    """默认放行 autoMemory 与安全扫描；具体用例可再覆盖。"""
    monkeypatch.setattr(
        "backend.chat.compaction_memory_flush._auto_memory_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "backend.memory.safety.get_scanner",
        lambda: SimpleNamespace(scan_write=lambda text: SimpleNamespace(blocked=False)),
    )


# ==================== 小节解析 ====================


def test_parse_summary_sections_basic():
    sections = parse_summary_sections(SUMMARY)

    assert sections["决策"] == "采用方案A"
    assert sections["涉及文件与代码"] == "backend/a.py"
    assert sections["待办事项"] == "无"
    assert sections["目标"] == "做X"


def test_parse_summary_sections_multiline():
    text = "## 决策\n第一行\n第二行\n## 关键事实\n事实"

    sections = parse_summary_sections(text)

    assert sections["决策"] == "第一行\n第二行"
    assert sections["关键事实"] == "事实"


def test_parse_summary_sections_skips_previous_summary():
    text = "## 上次摘要\n旧摘要正文\n## 决策\n新决策"

    sections = parse_summary_sections(text)

    assert "上次摘要" not in sections
    assert sections["决策"] == "新决策"


def test_parse_summary_sections_empty_text():
    assert parse_summary_sections("") == {}


# ==================== 事实构建 ====================


def test_build_flush_facts_order_and_placeholder_skip():
    facts = build_flush_facts(SUMMARY)

    # 只取 决策 / 涉及文件与代码 / 关键事实 / 待办事项（后者为“无”被跳过）
    assert [section for section, _ in facts] == ["决策", "涉及文件与代码", "关键事实"]
    assert facts[0][1] == "采用方案A"


def test_build_flush_facts_truncates_long_section():
    summary = "## 决策\n" + ("长" * 1000)

    facts = build_flush_facts(summary)

    assert len(facts) == 1
    assert len(facts[0][1]) <= MAX_FACT_CHARS
    assert facts[0][1].endswith("…")


def test_build_flush_facts_redacts_secrets():
    summary = "## 关键事实\nkey=sk-abcdefghijklmnop123456"

    facts = build_flush_facts(summary)

    assert len(facts) == 1
    assert "sk-abcdefghijklmnop123456" not in facts[0][1]
    assert "sk-[已脱敏]" in facts[0][1]


def test_build_flush_facts_dedupes_identical_text():
    summary = "## 决策\n同样的内容\n## 关键事实\n同样的内容"

    facts = build_flush_facts(summary)

    assert len(facts) == 1
    assert facts[0][0] == "决策"


def test_build_flush_facts_caps_count():
    summary = (
        "## 决策\n决策内容\n"
        "## 涉及文件与代码\nbackend/a.py\n"
        "## 关键事实\n事实内容\n"
        "## 待办事项\n待办内容\n"
    )

    facts = build_flush_facts(summary)

    assert len(facts) <= MAX_FACTS
    assert len(facts) == 4


# ==================== 写入层 ====================


def test_flush_disabled_returns_zero():
    manager = _FakeManager()

    count = flush_compaction_summary(
        "s1", SUMMARY, memory_manager=manager, enabled=False
    )

    assert count == 0
    assert manager.calls == []


def test_flush_respects_auto_memory_off(monkeypatch):
    monkeypatch.setattr(
        "backend.chat.compaction_memory_flush._auto_memory_enabled",
        lambda: False,
    )
    manager = _FakeManager()

    count = flush_compaction_summary("s1", SUMMARY, memory_manager=manager)

    assert count == 0
    assert manager.calls == []


def test_flush_writes_episodic_with_metadata():
    manager = _FakeManager()

    count = flush_compaction_summary("s1", SUMMARY, memory_manager=manager)

    assert count == 3
    first = manager.calls[0]
    assert first["memory_type"] == "episodic"
    assert first["importance"] == 7
    assert "compaction_flush" in first["tags"]
    assert first["session_id"] == "s1"
    assert first["metadata"]["source"] == "compaction_flush"
    assert first["metadata"]["section"] == "决策"
    assert "决策" in first["title"]
    assert "采用方案A" in first["content"]


def test_flush_passes_agent_id():
    manager = _FakeManager()

    flush_compaction_summary(
        "s1", SUMMARY, memory_manager=manager, agent_id="researcher"
    )

    assert all(call["agent_id"] == "researcher" for call in manager.calls)


def test_flush_skips_fact_blocked_by_scanner(monkeypatch):
    monkeypatch.setattr(
        "backend.memory.safety.get_scanner",
        lambda: SimpleNamespace(scan_write=lambda text: SimpleNamespace(blocked=True)),
    )
    manager = _FakeManager()

    count = flush_compaction_summary("s1", SUMMARY, memory_manager=manager)

    assert count == 0
    assert manager.calls == []


def test_flush_swallows_manager_exceptions():
    manager = _FakeManager(error=RuntimeError("db down"))

    count = flush_compaction_summary("s1", SUMMARY, memory_manager=manager)

    assert count == 0


def test_flush_empty_summary_returns_zero():
    manager = _FakeManager()

    assert flush_compaction_summary("s1", "", memory_manager=manager) == 0
    assert manager.calls == []
