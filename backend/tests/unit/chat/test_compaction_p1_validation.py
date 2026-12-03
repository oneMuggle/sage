"""
P1-3 摘要验证单元测试 — backend/chat/compaction.py

覆盖:
- 摘要 token 数 < 被替换消息 token 数 → 正常压缩
- 摘要 token 数 >= 被替换消息 token 数 → 抛 CompactionError（放弃压缩）
- 两条压缩路径（prompt 嵌入 / 前缀复用）行为一致
"""

import pytest

from backend.chat.compaction import (
    CompactionError,
    _validate_summary_smaller,
    compact_messages,
    compact_messages_with_prefix,
)

pytestmark = pytest.mark.unit


def _long_messages(n: int, chars: int = 400) -> list:
    """每条内容足够长，使被替换侧 token 数显著大于短摘要。"""
    return [
        {
            "role": "user" if i % 2 == 0 else "assistant",
            "content": "这是一段用于验证摘要体积的较长对话内容。" * (chars // 20),
        }
        for i in range(n)
    ]


def _short_messages(n: int) -> list:
    """每条内容极短，被替换侧 token 数很小。"""
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "嗯"}
        for i in range(n)
    ]


# ---- _validate_summary_smaller 直接测试 --------------------------------------


def test_validate_accepts_summary_smaller_than_shadowed():
    """摘要明显更小时，校验通过（不抛错）。"""
    _validate_summary_smaller("简短摘要", _long_messages(6))


def test_validate_rejects_summary_larger_than_shadowed():
    """摘要比被替换内容更大时，抛 CompactionError。"""
    with pytest.raises(CompactionError, match="摘要不比被替换内容小"):
        _validate_summary_smaller("很长" * 500, _short_messages(3))


def test_validate_rejects_summary_equal_to_shadowed():
    """摘要与被替换内容等大时也应拒绝（>= 语义）。"""
    messages = [{"role": "user", "content": "嗯"}]
    with pytest.raises(CompactionError):
        _validate_summary_smaller("嗯", messages)


# ---- compact_messages 路径 ---------------------------------------------------


@pytest.mark.asyncio()
async def test_compact_messages_succeeds_when_summary_smaller():
    """摘要比被替换内容小时，正常返回压缩结果。"""
    messages = _long_messages(10)

    async def _llm(prompt: str) -> str:
        return "## 目标\n完成测试\n## 决策\n无"

    new_messages, removed = await compact_messages(messages, _llm, keep_recent=2)

    assert removed == 8
    assert len(new_messages) == 3
    assert new_messages[0]["role"] == "assistant"
    assert "完成测试" in new_messages[0]["content"]


@pytest.mark.asyncio()
async def test_compact_messages_raises_when_summary_larger():
    """摘要比被替换内容更大时，抛 CompactionError——调用方据此跳过压缩。"""
    messages = _short_messages(4)

    async def _llm(prompt: str) -> str:
        return "很长的摘要内容" * 500

    with pytest.raises(CompactionError, match="摘要不比被替换内容小"):
        await compact_messages(messages, _llm, keep_recent=1)


@pytest.mark.asyncio()
async def test_compact_messages_empty_digest_still_raises_before_validation():
    """空摘要仍然走原有分支（摘要为空），不被 P1-3 校验掩盖。"""
    messages = _long_messages(10)

    async def _llm(prompt: str) -> str:
        return "   "

    with pytest.raises(CompactionError, match="空摘要"):
        await compact_messages(messages, _llm, keep_recent=2)


# ---- compact_messages_with_prefix 路径 ---------------------------------------


class _FakeResponse:
    def __init__(self, content: str):
        self.content = content


class _FakeClient:
    def __init__(self, content: str):
        self._content = content

    async def chat(self, messages):
        return _FakeResponse(self._content)


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_succeeds_when_summary_smaller():
    """前缀复用路径：摘要更小时正常压缩。"""
    messages = _long_messages(10)
    new_messages, removed = await compact_messages_with_prefix(
        messages, _FakeClient("## 目标\n完成测试"), keep_recent=2
    )

    assert removed == 8
    assert len(new_messages) == 3
    assert "完成测试" in new_messages[0]["content"]


@pytest.mark.asyncio()
async def test_compact_messages_with_prefix_raises_when_summary_larger():
    """前缀复用路径：摘要更大时同样拒绝压缩。"""
    messages = _short_messages(4)
    with pytest.raises(CompactionError, match="摘要不比被替换内容小"):
        await compact_messages_with_prefix(
            messages, _FakeClient("很长的摘要内容" * 500), keep_recent=1
        )
