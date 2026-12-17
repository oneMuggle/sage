"""代码任务影响简报（Impact Brief）单测（P2-Y，round5 批次 D）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.orchestration.impact_brief import (
    IMPACT_BRIEF_MAX_ITEM_CHARS,
    IMPACT_BRIEF_MAX_ITEMS_PER_FIELD,
    IMPACT_BRIEF_SCOUT_SECTION,
    MAX_SEED_CANDIDATE_FILES,
    build_impact_seed,
    extract_goal_terms,
    parse_impact_brief,
    render_impact_seed,
    scan_candidate_files,
    summarize_impact_seed,
)

pytestmark = pytest.mark.unit


def _write(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# 目标关键词提取
# ---------------------------------------------------------------------------


def test_extract_goal_terms_pulls_identifiers_and_paths():
    terms = extract_goal_terms(
        "修复 ChatDispatcher.dispatch() 的报错，重点看 `plan_preflight` 与 "
        "backend/orchestration/plan_freeze.py"
    )
    assert "chatdispatcher" in terms
    assert "dispatch" in terms
    assert "plan_preflight" in terms
    assert "plan_freeze" in terms
    assert "backend/orchestration/plan_freeze.py" in terms
    assert len(terms) == len(set(terms))


def test_extract_goal_terms_filters_stopwords_and_short_tokens():
    terms = extract_goal_terms("please fix the bug in the login flow, use ab")
    assert "login" in terms
    assert "flow" in terms
    for noise in ("please", "fix", "the", "bug", "ab", "use"):
        assert noise not in terms


def test_extract_goal_terms_empty_goal():
    assert extract_goal_terms("") == []
    assert extract_goal_terms("   ") == []


def test_extract_goal_terms_respects_limit():
    goal = " ".join(f"identifier_{i:02d}" for i in range(40))
    terms = extract_goal_terms(goal, limit=5)
    assert len(terms) == 5


# ---------------------------------------------------------------------------
# 候选文件扫描
# ---------------------------------------------------------------------------


def _sample_repo(tmp_path: Path) -> Path:
    _write(
        tmp_path,
        "src/chat_dispatcher.py",
        "class ChatDispatcher:\n    def dispatch(self):\n        return 1\n",
    )
    _write(tmp_path, "src/other.py", "def dispatch():\n    return 2\n")
    _write(tmp_path, "src/unrelated.py", "x = 1\n")
    _write(tmp_path, "backend/tests/test_chat_dispatcher.py", "def test_x():\n    pass\n")
    return tmp_path


def test_scan_candidate_files_prioritizes_path_matches(tmp_path):
    root = _sample_repo(tmp_path)
    files, tests = scan_candidate_files(
        root, ["chatdispatcher", "chat", "dispatcher", "dispatch"]
    )
    assert files[0]["path"] == "src/chat_dispatcher.py"
    assert "dispatcher" in files[0]["matched_terms"]
    assert files[0]["language"] == "python"
    assert files[0]["lines"] >= 3
    paths = [item["path"] for item in files]
    assert "src/other.py" in paths  # 内容命中但路径不命中 → 排后
    assert paths.index("src/chat_dispatcher.py") < paths.index("src/other.py")
    assert "src/unrelated.py" not in paths
    assert [item["path"] for item in tests] == ["backend/tests/test_chat_dispatcher.py"]


def test_scan_candidate_files_excludes_sensitive_and_skipped_dirs(tmp_path):
    root = tmp_path
    _write(root, "secrets/credentials.py", "TOKEN = 'dispatch'\n")
    _write(root, "src/.env", "dispatch=1\n")
    _write(root, "node_modules/pkg/index.js", "function dispatch() {}\n")
    _write(root, ".hidden/secret.py", "def dispatch(): pass\n")
    _write(root, "src/real.py", "def dispatch():\n    pass\n")
    files, _tests = scan_candidate_files(root, ["dispatch"])
    assert [item["path"] for item in files] == ["src/real.py"]


def test_scan_candidate_files_caps_result_count(tmp_path):
    root = tmp_path
    for i in range(MAX_SEED_CANDIDATE_FILES + 5):
        _write(root, f"src/mod_{i:02d}.py", f"def mod_{i:02d}():\n    pass\n")
    files, _tests = scan_candidate_files(root, ["mod"])
    assert len(files) == MAX_SEED_CANDIDATE_FILES


# ---------------------------------------------------------------------------
# 仓库种子
# ---------------------------------------------------------------------------


def test_build_impact_seed_collects_repo_facts(tmp_path):
    root = tmp_path
    _write(root, "pyproject.toml", '[project]\nname = "demo"\n')
    _write(root, "backend/chat/plan_preflight.py", "def _scout():\n    pass\n")
    _write(root, "backend/tests/test_plan_preflight.py", "def test_scout():\n    pass\n")

    seed = build_impact_seed("重构 plan_preflight 的超时处理", root)

    assert seed is not None
    assert seed["root"] == str(root.resolve())
    assert "plan_preflight" in seed["terms"]
    assert isinstance(seed["tech_stack"], list)
    assert isinstance(seed["build_commands"], list)
    assert seed["candidate_files"][0]["path"] == "backend/chat/plan_preflight.py"
    assert seed["candidate_tests"][0]["path"] == "backend/tests/test_plan_preflight.py"


def test_build_impact_seed_missing_root_returns_none(tmp_path):
    assert build_impact_seed("重构 plan_preflight", tmp_path / "missing") is None


def test_render_impact_seed_compact_and_bounded():
    seed = {
        "tech_stack": ["Python", "React"],
        "build_commands": ["pytest"],
        "test_frameworks": ["pytest"],
        "lint_configs": ["ruff.toml"],
        "directory_layout": ["backend", "src"],
        "terms": ["plan_preflight"],
        "candidate_files": [
            {
                "path": "backend/orchestration/plan_preflight.py",
                "language": "python",
                "lines": 823,
                "matched_terms": ["plan_preflight"],
            }
        ],
        "candidate_tests": [
            {"path": "backend/tests/unit/test_plan_preflight.py", "matched_terms": ["plan_preflight"]}
        ],
    }
    text = render_impact_seed(seed)
    assert "技术栈" in text
    assert "Python" in text
    assert "backend/orchestration/plan_preflight.py" in text
    assert "test_plan_preflight.py" in text

    bounded = render_impact_seed(seed, max_chars=60)
    assert len(bounded) <= 61
    assert bounded.endswith("…")
    assert render_impact_seed(None) == ""
    assert render_impact_seed({}) == ""


def test_summarize_impact_seed_subset_shape():
    seed = {
        "root": "/repo",
        "tech_stack": ["Python"],
        "frameworks": ["fastapi"],
        "build_commands": ["pytest"],
        "test_frameworks": ["pytest"],
        "lint_configs": ["ruff.toml"],
        "directory_layout": ["backend"],
        "terms": ["plan_preflight"],
        "candidate_files": [
            {
                "path": "backend/plan_preflight.py",
                "language": "python",
                "lines": 10,
                "score": 9,
                "matched_terms": ["plan_preflight"],
            }
        ],
        "candidate_tests": [
            {"path": "backend/tests/test_plan_preflight.py", "matched_terms": ["plan_preflight"]}
        ],
    }
    summary = summarize_impact_seed(seed)
    assert summary["tech_stack"] == ["Python"]
    assert summary["terms"] == ["plan_preflight"]
    assert summary["candidate_files"] == [
        {
            "path": "backend/plan_preflight.py",
            "language": "python",
            "lines": 10,
            "matched_terms": ["plan_preflight"],
        }
    ]
    assert summary["candidate_tests"] == ["backend/tests/test_plan_preflight.py"]
    assert "root" not in summary
    assert "directory_layout" not in summary


# ---------------------------------------------------------------------------
# 影响简报解析
# ---------------------------------------------------------------------------


def test_parse_impact_brief_chinese_fields():
    raw = """## 相关文件
- backend/plan_preflight.py — scout 前置

## 关键事实
- 事实一（来源：x）

## 影响简报
- 改动层级: commit-effect
- 目标: 让 code 侦察先看仓库种子
- 范围: backend/orchestration/plan_preflight.py
- 范围外: 不改 web 后端
- 状态归属: scout_facts_detail → plan_preflight.py:_scout_facts_detail
- 提交汇点: plan_progress detail → emit_plan_progress
- 不变量: web 后端输出逐字不变
- 受影响文件: backend/orchestration/plan_preflight.py — 接线
- 受影响测试: backend/tests/unit/test_plan_preflight.py — 回归
- 验收标准: code 侦察产出影响简报
- 未决问题: 是否需要 UI 折叠
"""
    brief = parse_impact_brief(raw)
    assert brief is not None
    assert brief["change_layer"] == ["commit-effect"]
    assert brief["objective"] == ["让 code 侦察先看仓库种子"]
    assert brief["scope"] == ["backend/orchestration/plan_preflight.py"]
    assert brief["out_of_scope"] == ["不改 web 后端"]
    assert brief["state_owners"] == ["scout_facts_detail → plan_preflight.py:_scout_facts_detail"]
    assert brief["commit_sinks"] == ["plan_progress detail → emit_plan_progress"]
    assert brief["invariants"] == ["web 后端输出逐字不变"]
    assert brief["affected_files"] == ["backend/orchestration/plan_preflight.py — 接线"]
    assert brief["affected_tests"] == ["backend/tests/unit/test_plan_preflight.py — 回归"]
    assert brief["acceptance_criteria"] == ["code 侦察产出影响简报"]
    assert brief["unresolved_questions"] == ["是否需要 UI 折叠"]
    assert "notes" not in brief


def test_parse_impact_brief_english_aliases_and_bold():
    raw = """## Impact Brief
- **Change layer**: presentation, validation
- State owner: `FactReconBlock` → draft display owner
- Commit sink: POST /api/v1/questions/{id}/answer
- Invariants: focus must not steal
- Affected files: src/widgets/chat/FactReconBlock.tsx — renders
- Unresolved questions: TBD
- Out of scope: electron tray
- Acceptance criteria: dialog renders countdown
"""
    brief = parse_impact_brief(raw)
    assert brief is not None
    assert brief["change_layer"] == ["presentation, validation"]
    assert brief["state_owners"] == ["`FactReconBlock` → draft display owner"]
    assert brief["commit_sinks"] == ["POST /api/v1/questions/{id}/answer"]
    assert brief["invariants"] == ["focus must not steal"]
    assert brief["affected_files"] == ["src/widgets/chat/FactReconBlock.tsx — renders"]
    assert brief["unresolved_questions"] == ["TBD"]
    assert brief["out_of_scope"] == ["electron tray"]
    assert brief["acceptance_criteria"] == ["dialog renders countdown"]


def test_parse_impact_brief_continuation_and_notes():
    raw = """## 影响简报
- 受影响文件:
  - src/a.ts — 入口
  - src/b.ts — 共享组件
  - src/c.py:12 — 带行号延续行
- 备注: 这是未知键
- 一段自由说明
- 不变量: A 不变
"""
    brief = parse_impact_brief(raw)
    assert brief is not None
    assert brief["affected_files"] == [
        "src/a.ts — 入口",
        "src/b.ts — 共享组件",
        "src/c.py:12 — 带行号延续行",
    ]
    assert brief["invariants"] == ["A 不变"]
    assert brief["notes"] == ["备注: 这是未知键", "一段自由说明"]


def test_parse_impact_brief_stops_at_next_section():
    raw = """## 影响简报
- 不变量: A 不变

## 其他
- 不变量: B 应为别处
"""
    brief = parse_impact_brief(raw)
    assert brief is not None
    assert brief["invariants"] == ["A 不变"]


def test_parse_impact_brief_absent_or_empty_returns_none():
    assert parse_impact_brief("") is None
    assert parse_impact_brief("## 关键事实\n- 与简报无关") is None
    assert parse_impact_brief("## 影响简报\n\n## 下一节") is None


def test_parse_impact_brief_accepts_title_variants():
    for heading in (
        "## 影响简报（Impact Brief）",
        "## 影响简报 (Impact Brief)",
        "## Impact Brief",
        "### impact_brief",
    ):
        raw = f"{heading}\n- 不变量: A 不变\n"
        brief = parse_impact_brief(raw)
        assert brief is not None, heading
        assert brief["invariants"] == ["A 不变"]

    # 简报内部更深子标题进 notes 保守保留；后续同级小节结束简报范围。
    raw = (
        "## 影响简报（Impact Brief）\n"
        "### 子标题\n"
        "- 不变量: A 不变\n"
        "\n"
        "## 其他\n"
        "- 不变量: B 应为别处\n"
    )
    brief = parse_impact_brief(raw)
    assert brief is not None
    assert brief["invariants"] == ["A 不变"]
    assert any("子标题" in note for note in brief.get("notes", []))


def test_parse_impact_brief_caps_items_and_length():
    lines = ["## 影响简报"] + [f"- 不变量: inv-{i}" for i in range(15)]
    brief = parse_impact_brief("\n".join(lines))
    assert brief is not None
    assert len(brief["invariants"]) == IMPACT_BRIEF_MAX_ITEMS_PER_FIELD

    long_raw = "## 影响简报\n- 目标: " + "x" * 400
    brief = parse_impact_brief(long_raw)
    assert brief is not None
    assert len(brief["objective"][0]) == IMPACT_BRIEF_MAX_ITEM_CHARS + 1
    assert brief["objective"][0].endswith("…")


def test_scout_section_lists_required_keys():
    section = IMPACT_BRIEF_SCOUT_SECTION
    assert "影响简报" in section
    for label in (
        "改动层级",
        "目标",
        "范围",
        "范围外",
        "状态归属",
        "提交汇点",
        "不变量",
        "受影响文件",
        "受影响测试",
        "验收标准",
        "未决问题",
    ):
        assert label in section
