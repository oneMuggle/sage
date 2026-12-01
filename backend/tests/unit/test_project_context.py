"""
M6 项目上下文发现单元测试

覆盖向上发现顺序、sage 优先、去重、单文件/总量上限、render 格式、
缺失/非法路径不抛异常。
"""

from __future__ import annotations

import pytest

from backend.chat.project_context import (
    ARCH_MD_CHAR_CAP,
    ARCHITECTURE_NAV_HEADER,
    CONTEXT_GLOSSARY_HEADER,
    CONTEXT_MD_CHAR_CAP,
    PER_FILE_CHAR_CAP,
    RENDER_HEADER,
    SOURCE_ARCH_MD,
    SOURCE_CONTEXT_MD,
    TOTAL_CHAR_CAP,
    build_architecture_nav_block,
    build_context_glossary_block,
    discover_architecture_nav,
    discover_context_glossary,
    discover_project_context,
)

pytestmark = [
    pytest.mark.unit,
    # W5：移除整模块 Windows skip —— project_context 走纯 pathlib 读侧，
    # 从不 import wiki/files；个别 symlink 夹具用例已改能力探测 skip。
]


def test_upward_discovery_order_and_sage_first(tmp_path):
    """祖先在前、workspace 在后; 同级 SAGE.md 先于 CLAUDE.md。"""
    (tmp_path / "SAGE.md").write_text("root-sage", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "CLAUDE.md").write_text("sub-claude", encoding="utf-8")
    (sub / "SAGE.md").write_text("sub-sage", encoding="utf-8")
    deep = sub / "deep"
    deep.mkdir()  # workspace 根本身无指令文件

    ctx = discover_project_context(deep)

    contents = [e.content for e in ctx.entries]
    assert contents == ["root-sage", "sub-sage", "sub-claude"]
    assert [e.source for e in ctx.entries] == ["sage_md", "sage_md", "claude_md"]
    assert ctx.entries[0].path.endswith("SAGE.md")


def test_identical_content_deduped_by_hash(tmp_path):
    (tmp_path / "SAGE.md").write_text("same content", encoding="utf-8")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "CLAUDE.md").write_text("same content\n", encoding="utf-8")  # strip 后同内容

    ctx = discover_project_context(sub)
    assert len(ctx.entries) == 1
    assert ctx.entries[0].source == "sage_md"  # 祖先的 sage 先被发现


def test_per_file_cap_truncates_and_flags(tmp_path):
    big = "x" * (PER_FILE_CHAR_CAP + 1000)
    (tmp_path / "SAGE.md").write_text(big, encoding="utf-8")

    ctx = discover_project_context(tmp_path)
    assert len(ctx.entries) == 1
    assert len(ctx.entries[0].content) == PER_FILE_CHAR_CAP
    assert ctx.entries[0].truncated is True
    assert "[截断]" in ctx.render()


def test_total_cap_stops_injection(tmp_path):
    # 3 层嵌套目录各一个 6000 字符文件 = 18000 > 16000 上限
    # → 第 3 个被截断到剩余额度 (4000)
    level = tmp_path
    for name in ("a", "b", "c"):
        level = level / name
        level.mkdir()
        (level / "SAGE.md").write_text(name * 6000, encoding="utf-8")

    ctx = discover_project_context(level)
    total = sum(len(e.content) for e in ctx.entries)
    assert total == TOTAL_CHAR_CAP
    assert len(ctx.entries) == 3
    assert ctx.entries[-1].truncated is True
    assert len(ctx.entries[-1].content) == 4000


def test_render_format_contains_marker_and_paths(tmp_path):
    (tmp_path / "SAGE.md").write_text("指令内容", encoding="utf-8")

    ctx = discover_project_context(tmp_path)
    rendered = ctx.render()
    assert rendered.startswith(RENDER_HEADER)
    assert "SAGE.md" in rendered
    assert "[sage_md]" in rendered
    assert "指令内容" in rendered


def test_no_files_gives_empty_context(tmp_path):
    ctx = discover_project_context(tmp_path)
    # 注意: 祖先目录可能含真实 SAGE.md/CLAUDE.md — 用隔离深路径断言 render 非抛即可
    assert isinstance(ctx.render(), str)
    assert ctx.workspace_root == str(tmp_path.resolve())


def test_missing_and_invalid_roots_never_raise():
    ctx = discover_project_context("/nonexistent/path/definitely/not/here")
    assert ctx.entries == []
    assert ctx.render() == ""

    ctx2 = discover_project_context(None)  # 类型错误输入也不抛
    assert ctx2.entries == []
    assert ctx2.render() == ""


def test_symlink_escaping_workspace_is_refused(tmp_path):
    """审查加固: 符号链接指向工作区外的 SAGE.md (如 ~/.ssh/id_rsa) 不得注入。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    secret = outside / "secret.md"
    secret.write_text("TOP SECRET KEY MATERIAL", encoding="utf-8")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        (workspace / "SAGE.md").symlink_to(secret)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted (no SeCreateSymbolicLinkPrivilege)")

    ctx = discover_project_context(workspace)

    assert ctx.entries == []
    assert "TOP SECRET" not in ctx.render()


def test_symlink_within_workspace_is_allowed(tmp_path):
    """工作区内互链 (SAGE.md → 同目录真实文件) 放行注入。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    real = workspace / "real-notes.md"
    real.write_text("legit project notes", encoding="utf-8")
    try:
        (workspace / "SAGE.md").symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation not permitted (no SeCreateSymbolicLinkPrivilege)")

    ctx = discover_project_context(workspace)

    assert len(ctx.entries) == 1
    assert ctx.entries[0].content == "legit project notes"


def test_agents_md_discovered_as_lowest_priority(tmp_path):
    """C-1 (round5 批次 C): AGENTS.md 被发现, 但同级优先级低于 SAGE/CLAUDE。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "AGENTS.md").write_text("agents rules", encoding="utf-8")

    ctx = discover_project_context(workspace)

    assert len(ctx.entries) == 1
    assert ctx.entries[0].source == "agents_md"
    assert ctx.entries[0].content == "agents rules"


def test_agents_md_loses_to_sage_and_claude_at_same_level(tmp_path):
    """同级三文件齐备: SAGE > CLAUDE > AGENTS。"""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "SAGE.md").write_text("sage rules", encoding="utf-8")
    (workspace / "CLAUDE.md").write_text("claude rules", encoding="utf-8")
    (workspace / "AGENTS.md").write_text("agents rules", encoding="utf-8")

    ctx = discover_project_context(workspace)

    assert [e.source for e in ctx.entries] == ["sage_md", "claude_md", "agents_md"]
    assert "AGENTS.md" in RENDER_HEADER


# ── M1: CONTEXT.md / ARCHITECTURE.md 测试 (2026-12-01) ─────────────────────────


class TestContextGlossary:
    """CONTEXT.md (领域词汇表) 发现与渲染测试。"""

    def test_discover_context_glossary_returns_entry_when_exists(self, tmp_path):
        """工作区根目录有 CONTEXT.md 时返回 entry。"""
        (tmp_path / "CONTEXT.md").write_text("术语定义", encoding="utf-8")

        entry = discover_context_glossary(tmp_path)

        assert entry is not None
        assert entry.source == SOURCE_CONTEXT_MD
        assert entry.content == "术语定义"
        assert entry.truncated is False

    def test_discover_context_glossary_returns_none_when_missing(self, tmp_path):
        """工作区根目录无 CONTEXT.md 时返回 None。"""
        entry = discover_context_glossary(tmp_path)
        assert entry is None

    def test_discover_context_glossary_truncates_over_budget(self, tmp_path):
        """内容超过 CONTEXT_MD_CHAR_CAP 时截断并标注。"""
        big_content = "x" * (CONTEXT_MD_CHAR_CAP + 500)
        (tmp_path / "CONTEXT.md").write_text(big_content, encoding="utf-8")

        entry = discover_context_glossary(tmp_path)

        assert entry is not None
        assert len(entry.content) == CONTEXT_MD_CHAR_CAP
        assert entry.truncated is True

    def test_build_context_glossary_block_format(self, tmp_path):
        """渲染块包含正确的 header 和内容。"""
        (tmp_path / "CONTEXT.md").write_text("API: 应用程序接口", encoding="utf-8")

        block = build_context_glossary_block(tmp_path)

        assert block.startswith(CONTEXT_GLOSSARY_HEADER)
        assert "API: 应用程序接口" in block

    def test_build_context_glossary_block_empty_when_missing(self, tmp_path):
        """文件不存在时返回空串。"""
        block = build_context_glossary_block(tmp_path)
        assert block == ""

    def test_build_context_glossary_block_shows_truncation(self, tmp_path):
        """截断时渲染包含 [截断] 标注。"""
        big_content = "x" * (CONTEXT_MD_CHAR_CAP + 100)
        (tmp_path / "CONTEXT.md").write_text(big_content, encoding="utf-8")

        block = build_context_glossary_block(tmp_path)

        assert "[截断]" in block


class TestArchitectureNav:
    """ARCHITECTURE.md (架构导航) 发现与渲染测试。"""

    def test_discover_architecture_nav_returns_entry_when_exists(self, tmp_path):
        """工作区根目录有 ARCHITECTURE.md 时返回 entry。"""
        (tmp_path / "ARCHITECTURE.md").write_text("架构说明", encoding="utf-8")

        entry = discover_architecture_nav(tmp_path)

        assert entry is not None
        assert entry.source == SOURCE_ARCH_MD
        assert entry.content == "架构说明"
        assert entry.truncated is False

    def test_discover_architecture_nav_returns_none_when_missing(self, tmp_path):
        """工作区根目录无 ARCHITECTURE.md 时返回 None。"""
        entry = discover_architecture_nav(tmp_path)
        assert entry is None

    def test_discover_architecture_nav_truncates_over_budget(self, tmp_path):
        """内容超过 ARCH_MD_CHAR_CAP 时截断并标注。"""
        big_content = "x" * (ARCH_MD_CHAR_CAP + 500)
        (tmp_path / "ARCHITECTURE.md").write_text(big_content, encoding="utf-8")

        entry = discover_architecture_nav(tmp_path)

        assert entry is not None
        assert len(entry.content) == ARCH_MD_CHAR_CAP
        assert entry.truncated is True

    def test_build_architecture_nav_block_format(self, tmp_path):
        """渲染块包含正确的 header 和内容。"""
        (tmp_path / "ARCHITECTURE.md").write_text("前端 → 后端 → 数据库", encoding="utf-8")

        block = build_architecture_nav_block(tmp_path)

        assert block.startswith(ARCHITECTURE_NAV_HEADER)
        assert "前端 → 后端 → 数据库" in block

    def test_build_architecture_nav_block_empty_when_missing(self, tmp_path):
        """文件不存在时返回空串。"""
        block = build_architecture_nav_block(tmp_path)
        assert block == ""

    def test_build_architecture_nav_block_shows_truncation(self, tmp_path):
        """截断时渲染包含 [截断] 标注。"""
        big_content = "x" * (ARCH_MD_CHAR_CAP + 100)
        (tmp_path / "ARCHITECTURE.md").write_text(big_content, encoding="utf-8")

        block = build_architecture_nav_block(tmp_path)

        assert "[截断]" in block


class TestContextGlossaryAndArchitectureNavDoNotInterfere:
    """CONTEXT.md/ARCHITECTURE.md 不应影响现有的 SAGE.md/CLAUDE.md 发现。"""

    def test_existing_constraint_discovery_unaffected(self, tmp_path):
        """SAGE.md 发现仍然正常工作。"""
        (tmp_path / "SAGE.md").write_text("项目约束", encoding="utf-8")
        (tmp_path / "CONTEXT.md").write_text("术语", encoding="utf-8")
        (tmp_path / "ARCHITECTURE.md").write_text("架构", encoding="utf-8")

        ctx = discover_project_context(tmp_path)

        # 现有约束发现不包含 CONTEXT/ARCHITECTURE
        assert len(ctx.entries) == 1
        assert ctx.entries[0].source == "sage_md"
        assert ctx.entries[0].content == "项目约束"

    def test_all_three_files_can_coexist(self, tmp_path):
        """三种文件可以共存，各自独立渲染。"""
        (tmp_path / "SAGE.md").write_text("约束内容", encoding="utf-8")
        (tmp_path / "CONTEXT.md").write_text("术语定义", encoding="utf-8")
        (tmp_path / "ARCHITECTURE.md").write_text("架构说明", encoding="utf-8")

        # 约束发现
        ctx = discover_project_context(tmp_path)
        assert len(ctx.entries) == 1

        # 词汇表独立发现
        glossary_block = build_context_glossary_block(tmp_path)
        assert "术语定义" in glossary_block

        # 架构导航独立发现
        arch_block = build_architecture_nav_block(tmp_path)
        assert "架构说明" in arch_block
