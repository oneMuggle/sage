"""console 事件渲染层测试。"""
from __future__ import annotations

import io

from backend.cli.console_events import (
    KNOWN_STATES,
    EventRenderer,
    RenderAction,
    format_event_json,
    sanitize_terminal_text,
)


def test_known_states_match_backend_agent_state():
    from backend.core.legacy.agent_state import AgentState

    assert {state.value for state in AgentState} == KNOWN_STATES


def _renderer(**kwargs):
    out = io.StringIO()
    return out, EventRenderer(out, color=False, **kwargs)


def test_sanitize_strips_ansi_osc_and_controls():
    raw = "\x1b[31mred\x1b[0m \x1b]0;title\x07 text\x00\tok\n"
    assert sanitize_terminal_text(raw) == "red  text\tok\n"


def test_sanitize_handles_none():
    assert sanitize_terminal_text(None) == ""


def test_content_delta_streams_without_newline():
    out, renderer = _renderer()
    renderer.render({"state": "content_delta", "content": "你好"})
    renderer.render({"state": "content_delta", "content": "，Sage"})
    assert out.getvalue() == "你好，Sage"


def test_permission_request_returns_action():
    out, renderer = _renderer()
    event = {
        "state": "permission_request",
        "permission_request": {"request_id": "p1", "tool_name": "terminal"},
    }
    action = renderer.render(event)
    assert action == RenderAction("permission", {"request_id": "p1", "tool_name": "terminal"})
    assert out.getvalue() == ""


def test_question_returns_action():
    out, renderer = _renderer()
    event = {
        "state": "ask_user_question",
        "user_question": {"request_id": "q1", "question": "选哪个？"},
    }
    action = renderer.render(event)
    assert action == RenderAction("question", {"request_id": "q1", "question": "选哪个？"})
    assert out.getvalue() == ""


def test_tool_call_and_result_rendering():
    out, renderer = _renderer(max_tool_chars=10)
    renderer.render(
        {
            "state": "tool_call",
            "tool_call": {
                "id": "1",
                "type": "function",
                "function": {"name": "read_file", "arguments": '{"path": "/a"}'},
            },
        }
    )
    renderer.render(
        {
            "state": "tool_result",
            "tool_result": {"tool_call_id": "1", "content": "x" * 50, "is_error": True},
        }
    )
    text = out.getvalue()
    assert "→ read_file" in text
    assert '{"path": "/a"}' in text
    assert "✗" in text
    assert "…(+40 chars)" in text


def test_tool_call_without_args():
    out, renderer = _renderer()
    renderer.render(
        {"state": "tool_call", "tool_call": {"function": {"name": "list_dir", "arguments": ""}}}
    )
    assert "→ list_dir()" in out.getvalue()


def test_done_footer_with_stats_and_truncation():
    out, renderer = _renderer()
    renderer.render({"state": "content_delta", "content": "answer"})
    renderer.render(
        {
            "state": "done",
            "generation_stats": {"total_tokens": 123, "elapsed_ms": 1500},
            "finish_reason": "length",
        }
    )
    text = out.getvalue()
    assert "answer\n" in text
    assert "[完成 · 123 tokens · 1.5s · 输出被截断]" in text


def test_failed_footer_reads_structured_error():
    out, renderer = _renderer()
    renderer.render(
        {"state": "failed", "error": {"type": "llm_error", "message": "上游超时"}}
    )
    assert "[失败] 上游超时" in out.getvalue()


def test_retry_and_step_done():
    out, renderer = _renderer()
    renderer.render(
        {
            "state": "retry",
            "retry_info": {"attempt": 2, "max_attempts": 3, "reason": "timeout"},
        }
    )
    renderer.render({"state": "step_done", "step_index": 2})
    text = out.getvalue()
    assert "[重试] 2/3 timeout" in text
    assert "--- step 2 ---" in text


def test_unknown_state_hidden_unless_verbose():
    out, renderer = _renderer()
    renderer.render({"state": "mystery_event"})
    assert out.getvalue() == ""

    out, renderer = _renderer(verbose=True)
    renderer.render({"state": "mystery_event"})
    assert "[event] mystery_event" in out.getvalue()


def test_heartbeat_is_silent_even_verbose():
    out, renderer = _renderer(verbose=True)
    renderer.render({"state": "heartbeat"})
    assert out.getvalue() == ""


def test_tool_call_delta_is_silent_even_verbose():
    """P2-O：参数增量逐块到达 —— 即使 verbose 也不刷屏（正式调用由 acting/tool_call 渲染）。"""
    out, renderer = _renderer(verbose=True)
    renderer.render(
        {
            "state": "tool_call_delta",
            "tool_call_delta": {
                "index": 0,
                "id": "call_1",
                "name": "write_file",
                "arguments_delta": '{"path":',
            },
        }
    )
    assert out.getvalue() == ""


def test_format_event_json_is_compact_unicode():
    assert format_event_json({"state": "content_delta", "content": "你好"}) == (
        '{"state": "content_delta", "content": "你好"}'
    )


def test_markdown_buffers_until_complete_line():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "**hi**"})
    assert out.getvalue() == ""
    renderer.render({"state": "content_delta", "content": "\n"})
    assert out.getvalue() == "hi\n"


def test_markdown_flush_before_tool_call():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "lead"})
    renderer.render(
        {"state": "tool_call", "tool_call": {"function": {"name": "read_file", "arguments": ""}}}
    )
    text = out.getvalue()
    assert text.startswith("lead\n")
    assert "→ read_file()" in text


def test_markdown_done_flushes_partial_content():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "tail"})
    renderer.render({"state": "done"})
    assert "tail\n" in out.getvalue()
    assert "[完成" in out.getvalue()


def test_permission_request_flushes_markdown():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "partial"})
    action = renderer.render(
        {"state": "permission_request", "permission_request": {"request_id": "p1"}}
    )
    assert out.getvalue() == "partial\n"
    assert action is not None


def test_set_markdown_false_flushes_and_switches_to_raw():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "**x**"})
    renderer.set_markdown(False)
    assert out.getvalue() == "x\n"
    renderer.render({"state": "content_delta", "content": "raw"})
    assert out.getvalue() == "x\nraw"


def test_public_flush_outputs_pending_line():
    out, renderer = _renderer(markdown=True)
    renderer.render({"state": "content_delta", "content": "pending"})
    renderer.flush()
    assert out.getvalue() == "pending\n"
