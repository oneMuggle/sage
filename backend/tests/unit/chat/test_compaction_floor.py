"""确定性压缩底座（P1）：不依赖模型保留用户原话/锚点/技能账本/最近回复。"""

from __future__ import annotations

import json

from backend.chat.compaction_floor import (
    build_compaction_floor,
    floor_summary_content,
    strip_compaction_floor,
)


def _msgs():
    return [
        {"role": "user", "content": "修复 PR #3501 里的 spill://abc/def.txt 问题"},
        {"role": "assistant", "content": "稍等，我先读 backend/chat/spill.py"},
        {"role": "tool", "tool_call_id": "c1", "content": "FileNotFoundError: spill 缺失"},
        {"role": "user", "content": "改完后跑 pytest backend/tests/unit/chat"},
        {"role": "assistant", "content": "已修改完成"},
    ]


def test_floor_keeps_recent_user_messages_verbatim():
    floor = build_compaction_floor(_msgs())
    assert "改完后跑 pytest" in floor
    assert "修复 PR #3501" in floor


def test_floor_extracts_identifiers():
    floor = build_compaction_floor(_msgs())
    assert "#3501" in floor
    assert "spill://abc/def.txt" in floor
    assert "backend/chat/spill.py" in floor
    assert "FileNotFoundError" in floor


def test_floor_respects_budgets():
    messages = [
        {"role": "user", "content": "x" * 5000},
        {"role": "user", "content": "y" * 5000},
    ]
    floor = build_compaction_floor(messages, user_budget_chars=600)
    assert len(floor) <= 1500


# ---------------------------------------------------------------------------
# P1-10: 锚点账本（类别化 + 词频优先 + 省略如实标注）
# ---------------------------------------------------------------------------


def test_anchor_frequency_orders_within_category():
    """同类锚点按词频优先（-count, -last_seen）：后出现但高频者排前。"""
    messages = [
        {"role": "user", "content": "先看 backend/b.py"},
        {"role": "user", "content": "再改 backend/a.py"},
        {"role": "user", "content": "继续改 backend/a.py"},
        {"role": "user", "content": "还是 backend/a.py"},
    ]
    floor = build_compaction_floor(messages)
    assert floor.index("backend/a.py") < floor.index("backend/b.py")


def test_anchor_renders_repeat_count():
    messages = [
        {"role": "user", "content": "改 backend/a.py"},
        {"role": "assistant", "content": "已改 backend/a.py"},
    ]
    floor = build_compaction_floor(messages)
    assert "backend/a.py (x2)" in floor


def test_anchor_category_cap_with_omission_note():
    """每类限量 15：超出部分不出行，但如实标注省略条数。"""
    messages = [
        {"role": "user", "content": "\n".join(f"看 d{i}/f{i}.py" for i in range(20))}
    ]
    floor = build_compaction_floor(messages, identifier_budget_chars=2000)
    # 省略标注行同样以「- 路径:」开头（冒号后紧跟括号），锚点行冒号后有空格
    path_lines = [line for line in floor.splitlines() if line.startswith("- 路径: ")]
    assert len(path_lines) == 15
    assert "（另有 5 条同类锚点未列出）" in floor


# ---------------------------------------------------------------------------
# P0: floor 修正包（旧 floor 剥离 / 携带旧摘要 / 凭证脱敏）
# ---------------------------------------------------------------------------


def test_strip_compaction_floor_removes_only_floor():
    text = (
        "摘要正文\n\n"
        "<compaction-floor>\n旧floor内容\n</compaction-floor>\n\n"
        "<read-files>\na.py\n</read-files>"
    )
    stripped = strip_compaction_floor(text)
    assert "compaction-floor" not in stripped
    assert "摘要正文" in stripped
    assert "<read-files>" in stripped


def test_strip_compaction_floor_handles_unclosed_tag():
    stripped = strip_compaction_floor("摘要\n<compaction-floor>\n未闭合")
    assert "compaction-floor" not in stripped
    assert "摘要" in stripped


def test_floor_redacts_credentials():
    messages = [
        {"role": "user", "content": "key: sk-abcdefghijklmnopqrstuvwx1234"}
    ]
    floor = build_compaction_floor(messages)
    assert "sk-abcdefghijklmnop" not in floor
    assert "已脱敏" in floor


def test_floor_summary_content_carries_previous_summary():
    messages = [
        {
            "role": "assistant",
            "content": (
                "[上下文已压缩] 此前对话摘要如下。\n"
                "旧摘要正文：用户想重构 auth 模块。\n\n"
                "<compaction-floor>\n旧floor\n</compaction-floor>"
            ),
        },
        {"role": "user", "content": "继续重构"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "先改 token 校验"},
    ]
    content = floor_summary_content(
        messages, previous_summary="旧摘要正文：用户想重构 auth 模块。"
    )
    assert "## 上次摘要" in content
    assert "用户想重构 auth 模块" in content
    assert "旧floor" not in content


def test_extract_previous_summary_strips_floor_and_file_ops():
    from backend.chat.compaction import (
        CONTINUATION_PREFIX,
        extract_previous_summary,
    )

    messages = [
        {
            "role": "assistant",
            "content": (
                CONTINUATION_PREFIX
                + "\n\n摘要正文\n\n"
                + "<compaction-floor>\n旧floor\n</compaction-floor>\n"
                + "<read-files>\na.py\n</read-files>"
            ),
        }
    ]
    assert extract_previous_summary(messages) == "摘要正文"


def test_build_summary_message_redacts_digest():
    from backend.chat.compaction import build_summary_message

    shadowed = [{"role": "user", "content": "x" * 2000}]
    message = build_summary_message(
        "leak sk-abcdefghijklmnopqrstuvwx1234",
        shadowed,
        include_floor=False,
    )
    assert "sk-abcdefghijklmnop" not in message["content"]
    assert "已脱敏" in message["content"]


def test_anchor_link_wins_over_embedded_path():
    """跨类去重：spill/URL 里的路径不再以「路径」类别重复列出。"""
    messages = [{"role": "user", "content": "打开 spill://abc/def.txt"}]
    floor = build_compaction_floor(messages)
    assert "spill://abc/def.txt" in floor
    assert "- 路径:" not in floor


# ---------------------------------------------------------------------------
# P1-10: 技能调用账本（ghost-skill 保留侧）
# ---------------------------------------------------------------------------


def _skill_call(skill, call_id="c1"):
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {
                    "name": "skill",
                    "arguments": json.dumps({"skill": skill}),
                },
            }
        ],
    }


def test_floor_keeps_skill_invocation_ledger():
    messages = _msgs() + [_skill_call("review-code"), _skill_call("deploy", "c2")]
    floor = build_compaction_floor(messages)
    assert "## 本段历史调用过的技能" in floor
    assert "- review-code" in floor
    assert "- deploy" in floor


def test_skill_ledger_sits_between_anchor_and_recent_reply_sections():
    messages = _msgs() + [_skill_call("deploy")]
    floor = build_compaction_floor(messages)
    assert (
        floor.index("## 关键锚点") < floor.index("## 本段历史调用过的技能")
        < floor.index("## 最近回复")
    )


def test_skill_ledger_dedupes_and_caps_first_seen_order():
    names = [f"skill-{chr(ord('a') + i)}" for i in range(12)]
    messages = [_skill_call(name, f"c{i}") for i, name in enumerate(names)]
    messages.append(_skill_call("skill-a", "dup"))
    floor = build_compaction_floor(messages)
    ledger_lines = [
        line
        for line in floor.splitlines()
        if line.startswith("- skill-")
    ]
    assert ledger_lines == [f"- skill-{chr(ord('a') + i)}" for i in range(10)]


def test_skill_ledger_accepts_dict_arguments_and_ignores_other_tools():
    dict_call = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "function": {"name": "skill", "arguments": {"skill": "scan"}}}
        ],
    }
    other_call = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c2",
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": "backend/a.py"}),
                },
            }
        ],
    }
    floor = build_compaction_floor([dict_call, other_call])
    # 技能账本只收 skill 工具：dict 形态参数可解析，其他工具不入账
    # （锚点账本只从消息 content 提取，tool_call 参数里的路径不入锚点）
    ledger = floor.split("## 本段历史调用过的技能")[1]
    assert "- scan" in ledger
    assert "read_file" not in ledger


def test_floor_summary_content_fallback_includes_skill_ledger():
    messages = _msgs() + [_skill_call("deploy")]
    content = floor_summary_content(messages)
    assert "## 本段历史调用过的技能" in content
    assert "- deploy" in content


# ---------------------------------------------------------------------------
# P1-10 精度过滤 / 决胜 / 省略标注 / 账本健壮性
# ---------------------------------------------------------------------------


def _anchor_section(floor):
    """只取锚点小节——最近用户请求会逐字回显原文，避免误判。"""
    return floor.split("## 关键锚点", 1)[1]


def test_commit_anchor_rejects_pure_digit_and_pure_letter_tokens():
    """「提交」须同时含数字与 a–f 字母：纯数字时间戳与纯字母单词不收。"""
    messages = [
        {
            "role": "user",
            "content": "时间戳 1234567890 单词 acceded 对比提交 f3ba0b610",
        }
    ]
    anchors = _anchor_section(
        build_compaction_floor(messages, identifier_budget_chars=2000)
    )
    assert "f3ba0b610" in anchors
    assert "1234567890" not in anchors
    assert "acceded" not in anchors


def test_commit_anchor_supports_64_hex_sha():
    """64 位十六进制（SHA-256）完整收录，不被截断成 40 位。"""
    sha = "a" * 63 + "1"
    floor = build_compaction_floor([{"role": "user", "content": f"快照 {sha} 已归档"}])
    assert sha in _anchor_section(floor)


def test_path_anchor_requires_extension():
    """「路径」末段须含扩展名：斜杠短语（either/or、TCP/IP、日期）不收。"""
    messages = [
        {
            "role": "user",
            "content": (
                "either/or 与 TCP/IP 以及 2026/12/08 都不是路径；"
                "真正的文件 backend/chat/spill.py"
            ),
        }
    ]
    anchors = _anchor_section(
        build_compaction_floor(messages, identifier_budget_chars=2000)
    )
    assert "backend/chat/spill.py" in anchors
    assert "either/or" not in anchors
    assert "TCP/IP" not in anchors
    assert "2026/12/08" not in anchors


def test_anchor_tiebreak_prefers_later_seen():
    """同词频同类别：后出现者（last_seen 更新）排前。"""
    messages = [
        {"role": "user", "content": "先看 backend/first.py"},
        {"role": "user", "content": "再看 backend/second.py"},
    ]
    anchors = _anchor_section(build_compaction_floor(messages))
    assert anchors.index("backend/second.py") < anchors.index("backend/first.py")


def test_link_anchor_strips_trailing_punctuation():
    """行文句号不得粘进链接 token。"""
    messages = [{"role": "user", "content": "文档见 https://example.com/page. 复制即用"}]
    anchors = _anchor_section(build_compaction_floor(messages))
    assert "- 链接: https://example.com/page" in anchors
    assert "https://example.com/page." not in anchors


def test_anchor_omission_note_survives_tight_budget():
    """总预算收紧时，省略标注仍须保留（未列出 ≠ 不存在）。"""
    messages = [
        {"role": "user", "content": "\n".join(f"看 d{i}/f{i}.py" for i in range(20))}
    ]
    floor = build_compaction_floor(messages, identifier_budget_chars=40)
    assert "（另有" in _anchor_section(floor)


def test_skill_ledger_truncation_note():
    """账本被预算截断时如实标注未列出的调用条数。"""
    names = [f"skill-{i:02d}-" + "x" * 50 for i in range(10)]
    messages = [_skill_call(name, f"c{i}") for i, name in enumerate(names)]
    floor = build_compaction_floor(messages)
    ledger = floor.split("## 本段历史调用过的技能", 1)[1]
    assert "个技能调用未列出" in ledger


def test_skill_ledger_skips_malformed_arguments():
    """坏 JSON / 非字符串技能名静默跳过，不影响后续合法条目。"""
    bad_json = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {"id": "c1", "function": {"name": "skill", "arguments": "{not json"}},
        ],
    }
    non_str = {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": "c2",
                "function": {
                    "name": "skill",
                    "arguments": json.dumps({"skill": 123}),
                },
            },
        ],
    }
    floor = build_compaction_floor(
        [bad_json, non_str, _skill_call("ok-skill", "c3")]
    )
    ledger = floor.split("## 本段历史调用过的技能", 1)[1]
    assert "- ok-skill" in ledger


def test_skill_ledger_sanitizes_long_multiline_names():
    """技能名折叠换行/制表并限长（带省略号），单行不超预算。"""
    raw = "line1\nline2\t" + "y" * 70
    floor = build_compaction_floor([_skill_call(raw)])
    ledger_lines = [
        line
        for line in floor.split("## 本段历史调用过的技能", 1)[1].splitlines()
        if line.startswith("- ")
    ]
    assert len(ledger_lines) == 1
    assert ledger_lines[0].startswith("- line1 line2 ")
    assert ledger_lines[0].endswith("…")
    assert len(ledger_lines[0]) <= 62
