"""H3 (压缩熔断器) + H4 (7节摘要) + M3 (续接提示) 单元测试。"""

from __future__ import annotations

import pytest

from backend.chat.compaction import (
    _COMPACTION_SYSTEM_PREFIX,
    COMPACTION_INSTRUCTION_ZH,
    CONTINUATION_PREFIX,
    CompactionCircuitBreaker,
    CompactionError,
    build_compaction_prompt,
    circuit_breaker,
    compact_messages,
    continuation_message,
)

# ── H3: CompactionCircuitBreaker ─────────────────────────────────────────────


class TestCompactionCircuitBreaker:
    def setup_method(self):
        circuit_breaker.reset()

    def teardown_method(self):
        circuit_breaker.reset()

    def test_initial_state_not_open(self):
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 0

    def test_single_failure_not_open(self):
        circuit_breaker.record_failure()
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 1

    def test_two_failures_not_open(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 2

    def test_three_failures_opens_breaker(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        assert circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 3

    def test_success_resets_counter(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        circuit_breaker.record_success()
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 0

    def test_success_after_two_failures_then_one_more_failure(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        circuit_breaker.record_success()
        circuit_breaker.record_failure()
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 1

    def test_reset_clears_state(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        circuit_breaker.reset()
        assert not circuit_breaker.is_open()
        assert circuit_breaker.failure_count == 0

    def test_max_failures_constant(self):
        assert CompactionCircuitBreaker.MAX_FAILURES == 3


class TestCircuitBreakerCooldown:
    """P0: 冷却半开——熔断打开后经过冷却窗口应放行一次探测。"""

    def test_half_open_after_cooldown(self):
        breaker = CompactionCircuitBreaker(cooldown_seconds=60.0)
        for _ in range(3):
            breaker.record_failure(now=100.0)
        assert breaker.is_open(now=130.0) is True
        # 冷却期满：半开放行一次，计数器清零
        assert breaker.is_open(now=161.0) is False
        assert breaker.failure_count == 0
        breaker.record_failure(now=200.0)
        assert breaker.is_open(now=200.0) is False
        assert breaker.failure_count == 1

    def test_success_clears_open_state(self):
        breaker = CompactionCircuitBreaker(cooldown_seconds=60.0)
        for _ in range(3):
            breaker.record_failure(now=10.0)
        assert breaker.is_open(now=20.0) is True
        breaker.record_success()
        assert breaker.is_open(now=20.0) is False
        assert breaker.failure_count == 0


class TestCircuitBreakerIntegration:
    """熔断器接入 compact_messages 的集成测试。"""

    def setup_method(self):
        circuit_breaker.reset()

    def teardown_method(self):
        circuit_breaker.reset()

    @pytest.mark.asyncio()
    async def test_compact_messages_raises_when_breaker_open(self):
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()
        circuit_breaker.record_failure()

        messages = [{"role": "user", "content": f"msg {i}"} for i in range(10)]
        with pytest.raises(CompactionError, match="circuit_breaker_open"):
            await compact_messages(messages, llm_chat_callable=None)

    @pytest.mark.asyncio()
    async def test_compact_messages_records_success(self):
        async def fake_llm(prompt: str) -> str:
            return "## 目标\n测试\n## 决策\n无\n## 关键事实\n无\n## 待办\n无"

        # 消息需足够长，使摘要（含续接包裹）比被压缩内容小
        messages = [
            {"role": "user" if i % 2 == 0 else "assistant",
             "content": f"这是一条足够长的消息用于测试压缩功能编号{i}" * 10}
            for i in range(10)
        ]
        await compact_messages(messages, fake_llm, keep_recent=3)
        assert circuit_breaker.failure_count == 0

    @pytest.mark.asyncio()
    async def test_compact_messages_records_failure_on_llm_error(self):
        async def failing_llm(prompt: str) -> str:
            raise RuntimeError("LLM error")

        messages = [{"role": "user", "content": f"msg {i}"} for i in range(10)]
        with pytest.raises(CompactionError, match="LLM 摘要调用失败"):
            await compact_messages(messages, failing_llm, keep_recent=3)
        assert circuit_breaker.failure_count == 1

    @pytest.mark.asyncio()
    async def test_compact_messages_records_failure_on_empty_digest(self):
        async def empty_llm(prompt: str) -> str:
            return ""

        messages = [{"role": "user", "content": f"msg {i}"} for i in range(10)]
        with pytest.raises(CompactionError, match="空摘要"):
            await compact_messages(messages, empty_llm, keep_recent=3)
        assert circuit_breaker.failure_count == 1


# ── H4: 7 节结构化摘要 ───────────────────────────────────────────────────────


class TestSevenSectionSummary:
    """H4: 摘要 prompt 包含 7 个必要小节。"""

    REQUIRED_SECTIONS = [
        "## 目标",
        "## 决策",
        "## 涉及文件与代码",
        "## 错误与修复",
        "## 关键事实",
        "## 待办事项",
        "## 当前状态与下一步",
    ]

    def test_compaction_system_prefix_has_all_sections(self):
        for section in self.REQUIRED_SECTIONS:
            assert section in _COMPACTION_SYSTEM_PREFIX, (
                f"Missing section: {section}"
            )

    def test_compaction_instruction_has_all_sections(self):
        for section in self.REQUIRED_SECTIONS:
            assert section in COMPACTION_INSTRUCTION_ZH, (
                f"Missing section: {section}"
            )

    def test_word_limit_is_600(self):
        assert "600 字" in _COMPACTION_SYSTEM_PREFIX
        assert "600 字" in COMPACTION_INSTRUCTION_ZH

    def test_build_compaction_prompt_includes_sections(self):
        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        prompt = build_compaction_prompt(messages)
        for section in self.REQUIRED_SECTIONS:
            assert section in prompt, f"Missing section in built prompt: {section}"


# ── M3: 续接提示 ─────────────────────────────────────────────────────────────


class TestContinuationMessage:
    """M3: 续接消息包含定向引导。"""

    def test_continuation_prefix_has_orientation(self):
        assert "请基于摘要继续工作" in CONTINUATION_PREFIX
        assert "不要重复已完成的任务" in CONTINUATION_PREFIX

    def test_continuation_message_includes_digest(self):
        digest = "## 目标\n测试目标\n## 当前状态与下一步\n继续开发"
        msg = continuation_message(digest)
        assert "测试目标" in msg
        assert "继续开发" in msg

    def test_continuation_message_has_orientation_suffix(self):
        msg = continuation_message("some digest")
        assert "当前状态与下一步" in msg

    def test_continuation_message_structure(self):
        msg = continuation_message("摘要内容")
        assert msg.startswith(CONTINUATION_PREFIX)
        assert "摘要内容" in msg
        assert msg.endswith("当前任务请参见上方摘要的「当前状态与下一步」节。")
