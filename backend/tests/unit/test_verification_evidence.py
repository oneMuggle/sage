"""P2-V：编辑感知验证证据账本（verification_evidence）单元测试。"""

from __future__ import annotations

import json

import pytest

from backend.chat.verification_evidence import (
    VerificationEvidenceLedger,
    analyze_messages,
    build_verify_gate_reminder,
    is_code_path,
    is_verification_command,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "path",
    [
        "src/app.py",
        "backend/services/x.py",
        "web/src/App.tsx",
        "a.js",
        "main.go",
        "lib.rs",
        "scripts/run.sh",
        "deploy.ps1",
        "package.json",
        "config.yaml",
        "Cargo.toml",
        "styles/site.css",
        "index.html",
    ],
)
def test_is_code_path_true(path):
    assert is_code_path(path) is True


@pytest.mark.parametrize(
    "path",
    [
        "README.md",
        "docs/guide.MD",
        "notes.txt",
        "paper.tex",
        "report.docx",
        "slides.pptx",
        "table.csv",
        "chart.png",
        "",
        "Makefile",
    ],
)
def test_is_code_path_false(path):
    assert is_code_path(path) is False


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "python -m pytest backend/tests/unit/test_x.py",
        "python3 -m unittest discover",
        "npx vitest run",
        "vitest",
        "npm test",
        "npm run test:unit",
        "pnpm test",
        "yarn test",
        "npx tsc --noEmit",
        "tsc -p tsconfig.json",
        "cargo test",
        "go test ./...",
        "cd backend && pytest -q",
        "pytest | tail -5",
        "ruff check backend/",
        "mypy backend",
    ],
)
def test_is_verification_command_true(command):
    assert is_verification_command(command) is True


@pytest.mark.parametrize(
    "command",
    [
        "ls -la",
        "echo pytest",
        "git status",
        "cat README.md",
        "python script.py",
        "npm run build",
        "pytest_runner --help",
        "",
    ],
)
def test_is_verification_command_false(command):
    assert is_verification_command(command) is False


def test_ledger_requires_fresh_passing_verification_after_code_edit():
    ledger = VerificationEvidenceLedger()
    assert ledger.needs_verification() is False
    assert ledger.has_code_edits is False

    ledger.record_edit("src/a.py")
    assert ledger.has_code_edits is True
    assert ledger.needs_verification() is True
    assert ledger.last_code_edit_path == "src/a.py"

    # 失败验证不算新鲜证据
    ledger.record_verification("pytest -q", exit_code=1)
    assert ledger.needs_verification() is True

    # 通过验证 → 新鲜证据
    ledger.record_verification("pytest -q", exit_code=0)
    assert ledger.needs_verification() is False

    # 再次编辑代码 → 证据重新变旧
    ledger.record_edit("src/b.py")
    assert ledger.needs_verification() is True
    ledger.record_verification("npx tsc --noEmit", exit_code=0)
    assert ledger.needs_verification() is False


def test_ledger_ignores_prose_and_non_verification_commands():
    ledger = VerificationEvidenceLedger()
    ledger.record_edit("README.md")
    ledger.record_edit("docs/guide.txt")
    assert ledger.has_code_edits is False
    assert ledger.needs_verification() is False

    ledger.record_edit("src/a.py")
    ledger.record_verification("echo hi", exit_code=0)  # 非白名单命令不算证据
    assert ledger.needs_verification() is True
    ledger.record_verification("pytest", exit_code=0)
    assert ledger.needs_verification() is False
    # 验证通过后改 prose 不使代码证据失效
    ledger.record_edit("NOTES.md")
    assert ledger.needs_verification() is False


def test_ledger_unknown_exit_code_is_not_fresh_evidence():
    ledger = VerificationEvidenceLedger()
    ledger.record_edit("src/a.py")
    ledger.record_verification("pytest", exit_code=None)
    assert ledger.needs_verification() is True
    ledger.record_verification("pytest", exit_code=0)
    assert ledger.needs_verification() is False


def _assistant_tool_call(call_id: str, name: str, args: dict) -> dict:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


def _tool_result(call_id: str, payload: dict) -> dict:
    return {
        "role": "tool",
        "tool_call_id": call_id,
        "content": json.dumps(payload, ensure_ascii=False),
    }


def test_analyze_messages_code_edit_then_no_verification():
    messages = [
        {"role": "user", "content": "改代码"},
        _assistant_tool_call("c1", "write_file", {"path": "src/a.py", "content": "x"}),
        _tool_result("c1", {"success": True}),
        {"role": "assistant", "content": "改好了"},
    ]
    ledger = analyze_messages(messages)
    assert ledger.has_code_edits is True
    assert ledger.needs_verification() is True


def test_analyze_messages_code_edit_then_passing_test():
    messages = [
        _assistant_tool_call("c1", "edit_file", {"path": "src/a.py"}),
        _tool_result("c1", {"ok": True}),
        _assistant_tool_call("c2", "bash", {"command": "pytest -q"}),
        _tool_result("c2", {"exit_code": 0, "stdout": "ok"}),
        {"role": "assistant", "content": "完成"},
    ]
    ledger = analyze_messages(messages)
    assert ledger.has_code_edits is True
    assert ledger.needs_verification() is False


def test_analyze_messages_failing_test_keeps_need():
    messages = [
        _assistant_tool_call("c1", "write_file", {"path": "src/a.py"}),
        _tool_result("c1", {"ok": True}),
        _assistant_tool_call("c2", "bash", {"command": "pytest -q"}),
        _tool_result("c2", {"exit_code": 1, "stdout": "failed"}),
    ]
    ledger = analyze_messages(messages)
    assert ledger.needs_verification() is True


def test_analyze_messages_edit_after_pass_becomes_stale_again():
    messages = [
        _assistant_tool_call("c1", "write_file", {"path": "src/a.py"}),
        _tool_result("c1", {"ok": True}),
        _assistant_tool_call("c2", "bash", {"command": "pytest"}),
        _tool_result("c2", {"exit_code": 0}),
        _assistant_tool_call("c3", "edit_file", {"path": "src/b.py"}),
        _tool_result("c3", {"ok": True}),
    ]
    ledger = analyze_messages(messages)
    assert ledger.needs_verification() is True
    assert ledger.last_code_edit_path == "src/b.py"


def test_analyze_messages_prose_only_is_not_code():
    messages = [
        _assistant_tool_call("c1", "write_file", {"path": "README.md"}),
        _tool_result("c1", {"ok": True}),
    ]
    ledger = analyze_messages(messages)
    assert ledger.has_code_edits is False
    assert ledger.needs_verification() is False


def test_analyze_messages_apply_patch_paths():
    messages = [
        _assistant_tool_call(
            "c1",
            "apply_patch",
            {"patches": [{"file_path": "src/a.py"}, {"file_path": "docs/x.md"}]},
        ),
        _tool_result("c1", {"ok": True}),
    ]
    ledger = analyze_messages(messages)
    assert ledger.has_code_edits is True
    assert ledger.last_code_edit_path == "src/a.py"


def test_analyze_messages_tolerates_malformed_messages():
    ledger = analyze_messages(
        [
            None,
            "bad",
            {"role": "assistant", "tool_calls": "notalist"},
            {"role": "assistant", "tool_calls": [{"function": None}]},
            {"role": "tool", "tool_call_id": "missing"},
        ]
    )
    assert ledger.needs_verification() is False


def test_build_verify_gate_reminder_env_gate(monkeypatch):
    ledger = VerificationEvidenceLedger()
    ledger.record_edit("src/a.py")

    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "0")
    assert build_verify_gate_reminder(ledger) is None

    monkeypatch.setenv("SAGE_VERIFY_ON_STOP", "1")
    reminder = build_verify_gate_reminder(ledger)
    assert reminder is not None
    assert "验证" in reminder

    # 默认（未设置 env）开启
    monkeypatch.delenv("SAGE_VERIFY_ON_STOP", raising=False)
    assert build_verify_gate_reminder(ledger) is not None

    # 不需要验证时返回 None
    ledger.record_verification("pytest", exit_code=0)
    assert build_verify_gate_reminder(ledger) is None
