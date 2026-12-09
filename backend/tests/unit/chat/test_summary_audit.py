"""P1-A: 摘要质量审计 + 一次纠错重试。"""

from __future__ import annotations

import pytest

from backend.chat.summary_audit import (
    FULL_SECTIONS,
    INCREMENTAL_SECTIONS,
    audit_summary,
    audit_with_repair,
    build_repair_instruction,
)

ANCHORS = "#3501 backend/chat/spill.py abc1234def https://example.com/a"


def _msgs():
    return [
        {"role": "user", "content": "修复 {} 里的问题".format(ANCHORS)},
        {"role": "assistant", "content": "已查看"},
    ]


def _digest(sections=FULL_SECTIONS, anchors=ANCHORS, extra=""):
    body = "\n".join("## {}\n内容".format(section) for section in sections)
    return body + "\n" + anchors + extra


def test_complete_full_summary_passes():
    audit = audit_summary(_digest(), _msgs())
    assert audit.ok
    assert audit.missing_sections == ()
    assert audit.missing_anchors == ()


def test_missing_section_detected():
    sections = tuple(s for s in FULL_SECTIONS if s != "错误与修复")
    audit = audit_summary(_digest(sections), _msgs())
    assert not audit.ok
    assert audit.missing_sections == ("错误与修复",)


def test_duplicated_section_detected():
    digest = _digest() + "\n## 目标\n重复"
    audit = audit_summary(digest, _msgs())
    assert not audit.ok
    assert "目标" in audit.duplicated_sections


def test_missing_anchor_detected():
    digest = _digest(anchors="")
    audit = audit_summary(digest, _msgs())
    assert not audit.ok
    assert "#3501" in audit.missing_anchors
    assert "backend/chat/spill.py" in audit.missing_anchors


def test_incremental_requires_four_sections():
    digest = _digest(sections=INCREMENTAL_SECTIONS)
    assert audit_summary(digest, _msgs(), incremental=True).ok
    audit = audit_summary(digest, _msgs(), incremental=False)
    assert not audit.ok
    assert set(audit.missing_sections) == set(FULL_SECTIONS) - set(INCREMENTAL_SECTIONS)


def test_no_anchor_requirement_when_messages_have_none():
    audit = audit_summary(_digest(), [{"role": "user", "content": "普通请求"}])
    assert audit.ok


def test_repair_instruction_lists_problems():
    audit = audit_summary("## 目标\nx", _msgs())
    instruction = build_repair_instruction(audit)
    assert "补齐" in instruction
    assert "#3501" in instruction


@pytest.mark.asyncio()
async def test_no_repair_when_audit_passes():
    calls = []

    async def repair(instruction):
        calls.append(instruction)
        return "should not be used"

    digest = _digest()
    out = await audit_with_repair(
        digest, _msgs(), incremental=False, repair_call=repair
    )
    assert out == digest
    assert calls == []


@pytest.mark.asyncio()
async def test_better_repair_adopted():
    bad = "## 目标\nx"
    good = _digest()

    async def repair(instruction):
        assert "#3501" in instruction
        return good

    out = await audit_with_repair(
        bad, _msgs(), incremental=False, repair_call=repair
    )
    assert out == good


@pytest.mark.asyncio()
async def test_worse_repair_keeps_original():
    bad = "## 目标\nx"

    async def repair(instruction):
        return "## 目标\n还是不好"

    out = await audit_with_repair(
        bad, _msgs(), incremental=False, repair_call=repair
    )
    assert out == bad


@pytest.mark.asyncio()
async def test_repair_exception_keeps_original():
    bad = "## 目标\nx"

    async def repair(instruction):
        raise RuntimeError("boom")

    out = await audit_with_repair(
        bad, _msgs(), incremental=False, repair_call=repair
    )
    assert out == bad
