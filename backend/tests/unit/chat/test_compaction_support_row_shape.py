"""compaction_support 持久化行兼容（P1-10 回归）。

生产自动压缩链路（``_maybe_auto_compact_session`` → ``get_active_segment``）
喂给压缩管线的是 ``session_repo.Message`` 行，其 ``tool_calls`` 字段是
**JSON 字符串**（写入端 ``json.dumps(..., ensure_ascii=False)``），而内存
dict 形态的 tool_calls 才是 list。曾因直接迭代字符串（按字符循环）导致
技能账本 / 文件操作清单 / 摘要 transcript / 配对校验在生产链路静默失效。
本文件用真实 ``Message`` 行形状钉住归一化行为。
"""

from __future__ import annotations

import json

from backend.chat.compaction_support import (
    SKILL_TOOL_NAME,
    extract_file_operations,
    extract_skill_invocations,
    post_compaction_validate,
    render_summary_transcript,
)
from backend.data.session_repo import Message


def _row(role, content="", tool_calls=None, tool_call_id=None, created_at=0):
    return Message(
        id=f"m-{created_at}",
        session_id="sess-1",
        role=role,
        content=content,
        created_at=created_at,
        tool_calls=(
            json.dumps(tool_calls, ensure_ascii=False)
            if tool_calls is not None
            else None
        ),
        tool_call_id=tool_call_id,
    )


def _skill_row(skill, call_id, created_at):
    calls = [
        {
            "id": call_id,
            "type": "function",
            "function": {
                "name": "skill",
                "arguments": json.dumps({"skill": skill}, ensure_ascii=False),
            },
        }
    ]
    return _row("assistant", tool_calls=calls, created_at=created_at)


def test_extract_skill_invocations_reads_json_string_tool_calls():
    rows = [_skill_row("review-code", "c1", 0), _skill_row("deploy", "c2", 1)]
    assert extract_skill_invocations(rows) == ("review-code", "deploy")


def test_extract_file_operations_reads_json_string_tool_calls():
    calls = [
        {
            "id": "c1",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": "backend/a.py"}),
            },
        },
        {
            "id": "c2",
            "function": {
                "name": "write_file",
                "arguments": json.dumps({"path": "backend/b.py"}),
            },
        },
    ]
    ops = extract_file_operations([_row("assistant", tool_calls=calls)])
    assert ops.read_files == ("backend/a.py",)
    assert ops.modified_files == ("backend/b.py",)


def test_render_summary_transcript_includes_tool_calls_from_json_string():
    calls = [
        {
            "id": "c1",
            "function": {
                "name": "skill",
                "arguments": json.dumps({"skill": "review"}),
            },
        }
    ]
    transcript = render_summary_transcript(
        [
            _row("assistant", tool_calls=calls, created_at=0),
            _row("tool", content="done", tool_call_id="c1", created_at=1),
        ]
    )
    assert "[tool_call:skill]" in transcript


def test_post_compaction_validate_pairs_tool_results_from_json_string():
    calls = [{"id": "c1", "function": {"name": "skill", "arguments": "{}"}}]
    messages = [
        _row("assistant", tool_calls=calls, created_at=0),
        _row("tool", content="ok", tool_call_id="c1", created_at=1),
    ]
    assert post_compaction_validate(messages).healthy is True


def test_post_compaction_validate_detects_true_orphan():
    """无配对调用的孤 tool 结果仍须判为不健康（归一化不能掩盖孤儿）。"""
    messages = [
        _row("assistant", content="切换话题", created_at=0),
        _row("tool", content="stale", tool_call_id="c9", created_at=1),
    ]
    assert post_compaction_validate(messages).healthy is False


def test_skill_tool_name_constant_matches_tools_layer():
    """SKILL_TOOL_NAME 双处定义（chat 层不 import tools 层）必须同步。"""
    from backend.tools.skill_tool import SKILL_TOOL_NAME as TOOLS_SKILL_TOOL_NAME

    assert SKILL_TOOL_NAME == TOOLS_SKILL_TOOL_NAME
