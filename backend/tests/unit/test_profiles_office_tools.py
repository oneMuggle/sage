"""Office 工具的 profile 可见性契约。

背景: office_create 于 2026-08-03 落地, 而 profile 白名单过滤 2026-08-01
才生效 —— 五个 office 工具从来没进过任何 profile 的 tools 列表, LLM 一直
看不见, 而 system prompt 已在声明这些能力。本文件锁住:

- primary 能看到全部 office 工具
- writer 能看到读写四件套, 但看不到 delete
- coder / researcher / memory_manager / reviewer 看不到任何 office 工具
- 未绑定工作区时 office_list / office_read 自动隐藏(requires_tool_context)
"""

from __future__ import annotations

import pytest

from backend.agents.profiles import create_default_agents
from backend.tools import ToolRegistry, register_all_tools
from backend.tools.context import ToolExecutionContext

pytestmark = pytest.mark.unit


@pytest.fixture()
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    register_all_tools(reg)
    # 2026-12-25 M10: 重型工具组默认延迟加载 —— 本文件验证 profile 白名单
    # 过滤契约，先把延迟组补齐再断言（延迟行为本身由 test_tool_groups.py 覆盖）。
    from backend.tools.tool_groups import get_deferred_group_manager

    _mgr = get_deferred_group_manager(reg)
    if _mgr is not None:
        for _group in _mgr.available_groups():
            _mgr.load(_group)
    return reg


@pytest.fixture()
def bound_ctx() -> ToolExecutionContext:
    """模拟已绑定工作区的 chat turn。"""
    return ToolExecutionContext(
        session_id="sess-vis",
        stream_id="stream-vis",
        binding_generation=1,
        office_doc_scope=frozenset(),
    )


def _profile(agent_id: str):
    return next(p for p in create_default_agents() if p.id == agent_id)


def _visible_office_tools(registry, ctx, allowed_tools):
    return sorted(
        s["name"]
        for s in registry.get_schemas_for_llm(context=ctx, allowed_tools=allowed_tools)
        if s["name"].startswith("office_")
    )


def test_primary_sees_all_office_tools(registry, bound_ctx):
    visible = _visible_office_tools(registry, bound_ctx, _profile("primary").tools)
    # 2026-09-09: PR-3 (office_archive) 给 primary 加了 archive, 测试同步更新。
    # 2026-09 Parity Batch-1: primary 经 *OFFICE_TOOLS 继承 PDF 三类 +
    # Word 模板两件, 测试同步更新。
    # 2026-09 Parity Batch-2: primary 经 *OFFICE_TOOLS 继承 office_analyze
    # (pandas 本地数据分析), 13 → 14 件。
    # 2026-09-10: primary 经 *JOURNAL_TOOLS 继承 journal 模板 4 件,
    # 14 → 18 件（按字母序插在 office_generate_pdf 与 office_list 之间）。
    # 2026-09-11 Round 9: primary 白名单补 office_parse_bibtex, 18 → 19 件
    # （按字母序插在 office_list 与 office_read 之间）。
    # 2026-09-11 Round 10: primary 经 *OFFICE_TOOLS 继承 office_lint_word,
    # 19 → 20 件（按字母序插在 office_journal_validate 与 office_list 之间）。
    # 2026-09-12 Round 12: primary 经 *OFFICE_TOOLS 继承 office_repair_word,
    # 20 → 21 件（按字母序插在 office_read_pdf_form 与 office_restore 之间）。
    # 2026-09-18 Round 39: primary 经 *OFFICE_TOOLS 继承 office_refresh_toc,
    # 21 → 22 件（office_read_pdf_form 之后、office_repair_word 之前）。
    # 2026-09-18 PPT 模板两件: primary 经 *OFFICE_TOOLS 继承
    # office_analyze_ppt_template / office_fill_ppt_template, 22 → 24 件。
    assert visible == [
        "office_analyze",
        "office_analyze_latex_template",
        "office_analyze_ppt_template",
        "office_analyze_word_template",
        "office_apply_word_style",
        "office_archive",
        "office_audit_latex",
        "office_audit_latex_pdf",
        "office_audit_word",
        "office_batch_audit",
        "office_check_latex_compliance",
        "office_compile_latex",
        "office_convert_word",
        "office_create",
        "office_delete",
        "office_extract_latex_project",
        "office_extract_rules",
        "office_fill_latex_template",
        "office_fill_pdf_form",
        "office_fill_ppt_template",
        "office_fill_word_template",
        "office_fix_word",
        "office_generate_pdf",
        "office_journal_fill_from_content",
        "office_journal_generate_article",
        "office_journal_parse_template",
        "office_journal_validate",
        "office_latexdiff",
        "office_lint_word",
        "office_list",
        "office_ooxml",
        "office_parse_bibtex",
        "office_read",
        "office_read_latex",
        "office_read_pdf",
        "office_read_pdf_form",
        "office_refill_word_template",
        "office_refresh_toc",
        "office_render_audit",
        "office_repair_word",
        "office_restore",
        "office_revise_word",
        "office_style_from_rulepack",
        "office_update",
    ]


def test_writer_sees_read_write_but_not_delete(registry, bound_ctx):
    visible = _visible_office_tools(registry, bound_ctx, _profile("writer").tools)
    # 2026-09-09: PR-3 (office_archive) 给 writer 加了 archive, 测试同步更新。
    # 2026-09 Parity Batch-1: writer 白名单补 PDF 三类 + Word 模板两件
    # （仍不给 office_delete）, 测试同步更新。
    # 2026-09 Parity Batch-2: writer 白名单补 office_analyze
    # （仍不给 office_delete）, 12 → 13 件。
    # 2026-09-10: writer 白名单补 journal 模板 4 件
    # （仍不给 office_delete）, 13 → 17 件（按字母序插在
    # office_generate_pdf 与 office_list 之间）。
    # 2026-09-11 Round 9: writer 白名单补 office_parse_bibtex, 17 → 18 件
    # （仍不给 office_delete）。
    # 2026-09-11 Round 10: writer 白名单补 office_lint_word, 18 → 19 件
    # （仍不给 office_delete）。
    # 2026-09-12 Round 12: writer 白名单补 office_repair_word, 19 → 20 件
    # （仍不给 office_delete）。
    # 2026-09-18 Round 39: writer 白名单补 office_refresh_toc, 20 → 21 件
    # （仍不给 office_delete）。
    # 2026-09-18 PPT 模板两件: writer 补 office_analyze_ppt_template /
    # office_fill_ppt_template, 21 → 23 件（仍不给 office_delete）。
    assert visible == [
        "office_analyze",
        "office_analyze_latex_template",
        "office_analyze_ppt_template",
        "office_analyze_word_template",
        "office_apply_word_style",
        "office_archive",
        "office_audit_latex",
        "office_audit_latex_pdf",
        "office_audit_word",
        "office_batch_audit",
        "office_check_latex_compliance",
        "office_compile_latex",
        "office_convert_word",
        "office_create",
        "office_extract_latex_project",
        "office_extract_rules",
        "office_fill_latex_template",
        "office_fill_pdf_form",
        "office_fill_ppt_template",
        "office_fill_word_template",
        "office_fix_word",
        "office_generate_pdf",
        "office_journal_fill_from_content",
        "office_journal_generate_article",
        "office_journal_parse_template",
        "office_journal_validate",
        "office_latexdiff",
        "office_lint_word",
        "office_list",
        "office_ooxml",
        "office_parse_bibtex",
        "office_read",
        "office_read_latex",
        "office_read_pdf",
        "office_read_pdf_form",
        "office_refill_word_template",
        "office_refresh_toc",
        "office_render_audit",
        "office_repair_word",
        "office_restore",
        "office_revise_word",
        "office_style_from_rulepack",
        "office_update",
    ]
    assert "office_delete" not in visible


@pytest.mark.parametrize("agent_id", ["coder", "researcher", "memory_manager", "reviewer"])
def test_other_profiles_see_no_office_tools(registry, bound_ctx, agent_id):
    assert _visible_office_tools(registry, bound_ctx, _profile(agent_id).tools) == []


def test_list_and_read_hidden_without_workspace_binding(registry):
    """未绑定工作区(context=None) → requires_tool_context 的工具自动隐藏。

    office_create / office_update / office_delete 的 requires_tool_context 是
    False(它们支持 file_path 模式), 所以仍可见 —— 这是有意的。2026-09
    Parity Batch-1: 写三件(office_generate_pdf / office_fill_pdf_form /
    office_fill_word_template)同样是 file_path 模式 → False 仍可见; 读三件
    (office_read_pdf / office_read_pdf_form / office_analyze_word_template)
    与 office_list/read/restore/archive 一样隐藏。2026-09 Parity Batch-2:
    office_analyze 是读类工具(同 office_read_pdf) → 隐藏。
    """
    visible = _visible_office_tools(registry, None, _profile("primary").tools)
    # 2026-09-11 Round 9: office_parse_bibtex 是纯文本解析（不触工作区），
    # requires_tool_context=False → 未绑定也可见。
    assert visible == [
        "office_convert_word",
        "office_create",
        "office_delete",
        "office_fill_latex_template",
        "office_fill_pdf_form",
        "office_fill_ppt_template",
        "office_fill_word_template",
        "office_generate_pdf",
        "office_parse_bibtex",
        "office_refill_word_template",
        "office_update",
    ]


def test_office_tools_are_in_current_default_constants():
    """白名单与差集迁移常量必须同步, 否则存量 DB 补不到 office 工具。"""
    from backend.agents import profiles

    primary_tools = set(_profile("primary").tools)
    assert primary_tools == set(profiles._PRIMARY_CURRENT_DEFAULT_TOOLS), (
        "primary 种子与 _PRIMARY_CURRENT_DEFAULT_TOOLS 不一致 —— "
        "存量 DB 会补不齐 office 工具"
    )
    writer_tools = set(_profile("writer").tools)
    assert writer_tools == set(profiles._WRITER_CURRENT_DEFAULT_TOOLS)
