"""P2（2026-12-18）：单 agent 可选 tool-less 完成 verifier（backend.chat.completion_verifier）。"""

from __future__ import annotations

import json

import pytest

from backend.chat import completion_verifier as cv

pytestmark = pytest.mark.unit


def _verdict_json(**overrides):
    payload = {
        "is_complete": False,
        "confidence": 0.9,
        "reasoning": "只给了计划未执行",
        "next_step": "运行测试并给出结果",
    }
    payload.update(overrides)
    return json.dumps(payload, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 开关
# ---------------------------------------------------------------------------


def test_enabled_default_off_and_truthy_values(monkeypatch):
    monkeypatch.delenv(cv.COMPLETION_VERIFIER_ENV, raising=False)
    assert cv.completion_verifier_enabled() is False
    for falsey in ("0", "false", "off", "no", ""):
        monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, falsey)
        assert cv.completion_verifier_enabled() is False
    for truthy in ("1", "true", "YES", " on "):
        monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, truthy)
        assert cv.completion_verifier_enabled() is True


# ---------------------------------------------------------------------------
# 消息解析
# ---------------------------------------------------------------------------


def test_latest_user_goal_takes_last_user_message_and_skips_system():
    messages = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "第一问"},
        {"role": "assistant", "content": "答"},
        {"role": "user", "content": "最终目标"},
        {"role": "assistant", "content": "最终答复"},
    ]
    assert cv.latest_user_goal(messages) == "最终目标"


def test_latest_user_goal_handles_multimodal_text_blocks_and_clips():
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "第一段"},
                {"type": "image_url", "image_url": {"url": "x"}},
                {"type": "text", "text": "x" * 1000},
            ],
        }
    ]
    goal = cv.latest_user_goal(messages)
    assert goal.startswith("第一段\n")
    assert len(goal) == cv.MAX_GOAL_CHARS


def test_latest_user_goal_empty_when_missing():
    assert cv.latest_user_goal([]) == ""
    assert cv.latest_user_goal([{"role": "assistant", "content": "a"}]) == ""


def test_latest_assistant_answer_skips_tool_call_turns():
    messages = [
        {"role": "user", "content": "g"},
        {
            "role": "assistant",
            "content": "中间思考",
            "tool_calls": [{"id": "c1", "function": {"name": "bash", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
        {"role": "assistant", "content": "最终答复"},
    ]
    assert cv.latest_assistant_answer(messages) == "最终答复"


def test_summarize_tool_usage_counts_and_latest_snippets():
    messages = [
        {"role": "user", "content": "g"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c1", "function": {"name": "read_file", "arguments": "{}"}},
                {"id": "c2", "function": {"name": "read_file", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "第一结果"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "c3", "function": {"name": "bash", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "c3", "content": "线1\n线2"},
        {"role": "assistant", "content": "done"},
    ]
    summary = cv.summarize_tool_usage(messages)
    assert "read_file×2" in summary
    assert "bash×1" in summary
    assert "最近工具结果（节选）" in summary
    assert "- 第一结果" in summary
    assert "- 线1 线2" in summary
    # 时间顺序：早结果在前
    assert summary.index("第一结果") < summary.index("线1 线2")


def test_summarize_tool_usage_no_tools():
    assert cv.summarize_tool_usage([{"role": "user", "content": "g"}]) == "工具调用：无"


def test_summarize_tool_usage_caps_name_count():
    messages = []
    for idx in range(cv.MAX_TOOL_NAMES + 3):
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": f"c{idx}", "function": {"name": f"tool_{idx}", "arguments": "{}"}}
                ],
            }
        )
    summary = cv.summarize_tool_usage(messages)
    assert "另有其它工具" in summary
    assert f"tool_{cv.MAX_TOOL_NAMES}" not in summary


# ---------------------------------------------------------------------------
# prompt / 解析 / 判定
# ---------------------------------------------------------------------------


def test_prompt_includes_goal_answer_tools_and_rules():
    prompt = cv.build_completion_verifier_prompt(
        "修复登录 bug", "已修复并添加测试", "工具调用：bash×1"
    )
    assert "修复登录 bug" in prompt
    assert "已修复并添加测试" in prompt
    assert "bash×1" in prompt
    assert "is_complete" in prompt
    assert "next_step" in prompt
    assert "0.6" in prompt


def test_prompt_placeholders_when_empty():
    prompt = cv.build_completion_verifier_prompt("", "", "")
    assert "（未提供目标）" in prompt
    assert "（无最终答复）" in prompt
    assert "工具调用：无" in prompt


def test_parse_verdict_valid_and_fenced():
    verdict = cv.parse_completion_verdict(_verdict_json())
    assert verdict is not None
    assert verdict.is_complete is False
    assert verdict.confidence == 0.9
    assert verdict.reasoning == "只给了计划未执行"
    assert verdict.next_step == "运行测试并给出结果"
    fenced = cv.parse_completion_verdict("```json\n" + _verdict_json() + "\n```")
    assert fenced is not None
    assert fenced.confidence == 0.9


def test_parse_verdict_extracts_embedded_json():
    raw = "判断如下：" + _verdict_json(is_complete=True, confidence=0.8) + " 谢谢"
    verdict = cv.parse_completion_verdict(raw)
    assert verdict is not None
    assert verdict.is_complete is True


@pytest.mark.parametrize("raw", ["", "not json", "[1,2]", '{"foo": 1}', None, 123])
def test_parse_verdict_malformed_returns_none(raw):
    assert cv.parse_completion_verdict(raw) is None


def test_parse_verdict_clamps_confidence():
    low = cv.parse_completion_verdict(_verdict_json(confidence=-2))
    high = cv.parse_completion_verdict(_verdict_json(confidence=5))
    bad = cv.parse_completion_verdict(_verdict_json(confidence="n/a"))
    assert low is not None
    assert low.confidence == 0.0
    assert high is not None
    assert high.confidence == 1.0
    assert bad is not None
    assert bad.confidence == 0.5


def test_vetoes_requires_incomplete_and_threshold():
    assert cv.CompletionVerdict(is_complete=False, confidence=0.6).vetoes() is True
    assert cv.CompletionVerdict(is_complete=False, confidence=0.59).vetoes() is False
    assert cv.CompletionVerdict(is_complete=True, confidence=0.99).vetoes() is False
    assert (
        cv.CompletionVerdict(
            is_complete=False, confidence=0.99, source="heuristic"
        ).vetoes()
        is False
    )


def test_verdict_to_dict_roundtrip_fields():
    d = cv.CompletionVerdict(
        is_complete=False, confidence=0.8, reasoning="r", next_step="n"
    ).to_dict()
    assert d == {
        "is_complete": False,
        "confidence": 0.8,
        "reasoning": "r",
        "next_step": "n",
        "source": "llm",
    }


# ---------------------------------------------------------------------------
# verify_completion / reminder
# ---------------------------------------------------------------------------


@pytest.mark.asyncio()
async def test_verify_completion_uses_injected_complete():
    seen = []

    async def complete(prompt: str) -> str:
        seen.append(prompt)
        return _verdict_json()

    verdict = await cv.verify_completion(
        "修复登录", "已完成", "工具调用：无", complete=complete
    )
    assert verdict is not None
    assert verdict.vetoes() is True
    assert seen
    assert "修复登录" in seen[0]


@pytest.mark.asyncio()
async def test_verify_completion_call_error_fails_open():
    async def boom(_prompt: str) -> str:
        raise RuntimeError("network down")

    verdict = await cv.verify_completion("g", "a", complete=boom)
    assert verdict is None


def test_build_completion_nudge_mentions_reason_and_next_step():
    nudge = cv.build_completion_nudge(
        cv.CompletionVerdict(
            is_complete=False,
            confidence=0.85,
            reasoning="缺少测试",
            next_step="补充单元测试",
        )
    )
    assert "0.85" in nudge
    assert "缺少测试" in nudge
    assert "补充单元测试" in nudge
    assert "无法完成" in nudge


def test_build_completion_nudge_defaults_when_fields_empty():
    nudge = cv.build_completion_nudge(
        cv.CompletionVerdict(is_complete=False, confidence=0.7)
    )
    assert "当前答复未能证明用户目标已达成" in nudge
    assert "补全目标中尚未完成的部分" in nudge


def _messages():
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "修好登录 bug 并跑测试"},
        {"role": "assistant", "content": "已修复"},
    ]


@pytest.mark.asyncio()
async def test_reminder_disabled_by_default_never_calls_llm(monkeypatch):
    monkeypatch.delenv(cv.COMPLETION_VERIFIER_ENV, raising=False)
    called = []

    async def complete(prompt: str) -> str:
        called.append(prompt)
        return _verdict_json()

    reminder = await cv.build_completion_verifier_reminder(
        _messages(), complete=complete
    )
    assert reminder is None
    assert called == []


@pytest.mark.asyncio()
async def test_reminder_returns_nudge_when_vetoed(monkeypatch):
    monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, "1")

    async def complete(prompt: str) -> str:
        assert "修好登录 bug 并跑测试" in prompt
        return _verdict_json()

    reminder = await cv.build_completion_verifier_reminder(
        _messages(), complete=complete
    )
    assert reminder is not None
    assert "只给了计划未执行" in reminder
    assert "运行测试并给出结果" in reminder


@pytest.mark.asyncio()
async def test_reminder_none_when_complete_or_low_confidence(monkeypatch):
    monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, "1")

    async def complete_ok(prompt: str) -> str:
        return _verdict_json(is_complete=True, confidence=0.95)

    async def complete_low(prompt: str) -> str:
        return _verdict_json(is_complete=False, confidence=0.4)

    assert (
        await cv.build_completion_verifier_reminder(
            _messages(), complete=complete_ok
        )
        is None
    )
    assert (
        await cv.build_completion_verifier_reminder(
            _messages(), complete=complete_low
        )
        is None
    )


@pytest.mark.asyncio()
async def test_reminder_fails_open_on_error_or_bad_json(monkeypatch):
    monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, "1")

    async def boom(prompt: str) -> str:
        raise RuntimeError("boom")

    async def garbage(prompt: str) -> str:
        return "not json at all"

    assert (
        await cv.build_completion_verifier_reminder(
            _messages(), complete=boom
        )
        is None
    )
    assert (
        await cv.build_completion_verifier_reminder(
            _messages(), complete=garbage
        )
        is None
    )


@pytest.mark.asyncio()
async def test_reminder_skips_without_user_goal(monkeypatch):
    monkeypatch.setenv(cv.COMPLETION_VERIFIER_ENV, "1")
    called = []

    async def complete(prompt: str) -> str:
        called.append(prompt)
        return _verdict_json()

    reminder = await cv.build_completion_verifier_reminder(
        [{"role": "system", "content": "sys"}], complete=complete
    )
    assert reminder is None
    assert called == []


def test_parse_verdict_handles_string_booleans():
    verdict = cv.parse_completion_verdict(_verdict_json(is_complete="false"))
    assert verdict is not None
    assert verdict.is_complete is False
    ok = cv.parse_completion_verdict(_verdict_json(is_complete="true"))
    assert ok is not None
    assert ok.is_complete is True
    assert cv.parse_completion_verdict(_verdict_json(is_complete="maybe")) is None


def test_parse_verdict_nan_confidence_is_neutral():
    raw = '{"is_complete": false, "confidence": NaN, "reasoning": "r"}'
    verdict = cv.parse_completion_verdict(raw)
    assert verdict is not None
    assert verdict.confidence == 0.5


def test_parse_verdict_extracts_object_before_trailing_braces():
    raw = _verdict_json(is_complete=False, confidence=0.9) + " 示例 {a} 说明 {b}"
    verdict = cv.parse_completion_verdict(raw)
    assert verdict is not None
    assert verdict.confidence == 0.9
