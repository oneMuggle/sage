# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G20：外部证据验收契约评估器单测（``backend.services.goal_evidence``）。

覆盖：requirement 解析（file/cmd/manual/上限/空行）、文件存在与 glob 检查、
shell 命令成功/失败/超时、manual 视为 advisory、hard_failures 过滤与
failed_evidence_fingerprint 确定性/去重语义。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.services.goal_evidence import (
    EVIDENCE_CMD_ALLOWLIST_ENV,
    MAX_EVIDENCE_REQUIREMENTS,
    EvidenceResult,
    evaluate_evidence,
    failed_evidence_fingerprint,
    hard_failures,
    parse_evidence_requirements,
)

pytestmark = pytest.mark.unit


def _py(code: str) -> str:
    """拼一条跨平台可用的 ``python -c`` 命令（双引号包exe与代码）。"""
    return f'"{sys.executable}" -c "{code}"'


class TestParseRequirements:
    def test_parses_file_cmd_manual_in_order(self) -> None:
        text = "\n".join(
            [
                "file reports/final.pdf",
                "cmd pytest -q tests/final_test.py",
                "人工确认报告口吻正确",
                "",
                "   ",
            ]
        )
        items = parse_evidence_requirements(text)
        assert items == [
            {
                "requirement": "file reports/final.pdf",
                "kind": "file",
                "target": "reports/final.pdf",
            },
            {
                "requirement": "cmd pytest -q tests/final_test.py",
                "kind": "cmd",
                "target": "pytest -q tests/final_test.py",
            },
            {
                "requirement": "人工确认报告口吻正确",
                "kind": "manual",
                "target": "",
            },
        ]

    def test_empty_and_non_string_returns_empty(self) -> None:
        assert parse_evidence_requirements(None) == []
        assert parse_evidence_requirements("") == []
        assert parse_evidence_requirements("   \n\t  ") == []

    def test_capped_at_max_requirements(self) -> None:
        text = "\n".join(f"file out/f{i}.txt" for i in range(30))
        items = parse_evidence_requirements(text)
        assert len(items) == MAX_EVIDENCE_REQUIREMENTS
        assert items[0]["target"] == "out/f0.txt"

    def test_prefix_without_target_falls_back_to_manual(self) -> None:
        items = parse_evidence_requirements("file \ncmd \n   ")
        assert [item["kind"] for item in items] == ["manual", "manual"]

    def test_case_insensitive_prefix(self) -> None:
        items = parse_evidence_requirements("FILE a.txt")
        assert len(items) == 1
        assert items[0]["kind"] == "file"
        assert items[0]["target"] == "a.txt"


class TestEvaluateFile:
    @pytest.mark.asyncio()
    async def test_existing_file_passes(self, tmp_path: Path) -> None:
        (tmp_path / "out.txt").write_text("ok", encoding="utf-8")
        results = await evaluate_evidence("file out.txt", cwd=str(tmp_path))
        assert len(results) == 1
        assert results[0].kind == "file"
        assert results[0].passed is True
        assert "命中" in results[0].detail

    @pytest.mark.asyncio()
    async def test_glob_matches_multiple(self, tmp_path: Path) -> None:
        (tmp_path / "r1.md").write_text("a", encoding="utf-8")
        (tmp_path / "r2.md").write_text("b", encoding="utf-8")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "deep.md").write_text("c", encoding="utf-8")
        results = await evaluate_evidence("file **/*.md", cwd=str(tmp_path))
        assert results[0].passed is True
        assert "命中 3 项" in results[0].detail

    @pytest.mark.asyncio()
    async def test_missing_file_fails(self, tmp_path: Path) -> None:
        results = await evaluate_evidence("file nope.txt", cwd=str(tmp_path))
        assert results[0].passed is False
        assert "文件尚未生成" in results[0].detail

    @pytest.mark.asyncio()
    async def test_absolute_path_ignores_cwd(self, tmp_path: Path) -> None:
        target = tmp_path / "abs.txt"
        target.write_text("x", encoding="utf-8")
        results = await evaluate_evidence(
            f"file {target}", cwd=str(tmp_path / "other")
        )
        assert results[0].passed is True


class TestEvaluateCmd:
    @pytest.mark.asyncio()
    async def test_exit_zero_passes(self, tmp_path: Path) -> None:
        results = await evaluate_evidence(
            f"cmd {_py('import sys; sys.exit(0)')}", cwd=str(tmp_path)
        )
        assert results[0].kind == "cmd"
        assert results[0].passed is True
        assert "退出码 0" in results[0].detail

    @pytest.mark.asyncio()
    async def test_nonzero_fails_with_output_tail(self, tmp_path: Path) -> None:
        results = await evaluate_evidence(
            "cmd " + _py("import sys; print('boom'); sys.exit(3)"),
            cwd=str(tmp_path),
        )
        assert results[0].passed is False
        assert "退出码 3" in results[0].detail
        assert "boom" in results[0].detail

    @pytest.mark.asyncio()
    async def test_timeout_fails(self, tmp_path: Path) -> None:
        results = await evaluate_evidence(
            f"cmd {_py('import time; time.sleep(5)')}",
            cwd=str(tmp_path),
            timeout_seconds=0.4,
        )
        assert results[0].passed is False
        assert "命令超时" in results[0].detail


class TestManualAndHelpers:
    @pytest.mark.asyncio()
    async def test_manual_is_advisory_passed(self) -> None:
        results = await evaluate_evidence("人工确认产物可读")
        assert len(results) == 1
        assert results[0].kind == "manual"
        assert results[0].passed is True
        assert results[0].advisory is True

    @pytest.mark.asyncio()
    async def test_empty_text_returns_empty(self) -> None:
        assert await evaluate_evidence("") == []
        assert await evaluate_evidence(None) == []

    def test_hard_failures_filters_advisory_and_passed(self) -> None:
        results: List[Dict[str, Any]] = [
            {
                "requirement": "file a.pdf",
                "kind": "file",
                "passed": False,
                "detail": "文件尚未生成",
                "advisory": False,
            },
            {
                "requirement": "人工确认",
                "kind": "manual",
                "passed": True,
                "detail": "",
                "advisory": True,
            },
            {
                "requirement": "file b.pdf",
                "kind": "file",
                "passed": True,
                "detail": "命中 1 项",
                "advisory": False,
            },
        ]
        failures = hard_failures(results)
        assert [item["requirement"] for item in failures] == ["file a.pdf"]
        assert hard_failures(None) == []
        assert hard_failures([]) == []

    def test_fingerprint_deterministic_order_independent(self) -> None:
        failures: List[Dict[str, Any]] = [
            {
                "requirement": "file b.pdf",
                "kind": "file",
                "passed": False,
                "detail": "",
                "advisory": False,
            },
            {
                "requirement": "file a.pdf",
                "kind": "file",
                "passed": False,
                "detail": "",
                "advisory": False,
            },
        ]
        fp = failed_evidence_fingerprint(failures)
        assert fp is not None
        assert len(fp) == 12
        assert fp == failed_evidence_fingerprint(list(reversed(failures)))
        assert failed_evidence_fingerprint([]) is None
        assert failed_evidence_fingerprint(None) is None
        assert fp != failed_evidence_fingerprint(failures[:1])

    def test_evidence_result_dict_roundtrip(self) -> None:
        result = EvidenceResult(
            requirement="file a.pdf",
            kind="file",
            passed=False,
            detail="文件尚未生成",
            advisory=False,
        )
        restored = EvidenceResult.from_dict(result.to_dict())
        assert restored == result
        empty = EvidenceResult.from_dict({})
        assert empty.kind == "manual"
        assert empty.passed is False


class TestG26CmdAllowlistAndEnv:
    """G26：cmd 白名单（fail-closed）+ 子进程环境脱敏。"""

    def test_cmd_allowlist_env_parsing(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services.goal_evidence import _cmd_allowlist

        monkeypatch.delenv(EVIDENCE_CMD_ALLOWLIST_ENV, raising=False)
        assert _cmd_allowlist() == []
        monkeypatch.setenv(
            EVIDENCE_CMD_ALLOWLIST_ENV, "  , pytest ,,npm test , pytest "
        )
        assert _cmd_allowlist() == ["pytest", "npm test"]

    def test_cmd_allowed_helper_matrix(self) -> None:
        from backend.services.goal_evidence import _cmd_allowed

        assert _cmd_allowed("pytest -q", []) is True  # 未配置 → 不限制
        assert _cmd_allowed("pytest -q", ["pytest"]) is True
        assert _cmd_allowed("pytest", ["pytest"]) is True  # 精确等值
        assert _cmd_allowed("pytestx -q", ["pytest"]) is False  # 须词边界
        assert _cmd_allowed("npm test -- --runInBand", ["npm test"]) is True
        assert _cmd_allowed("rm -rf /", ["pytest", "npm test"]) is False

    @pytest.mark.asyncio()
    async def test_allowlist_unset_allows_command(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv(EVIDENCE_CMD_ALLOWLIST_ENV, raising=False)
        results = await evaluate_evidence(
            f"cmd {_py('print(1)')}", cwd=str(tmp_path)
        )
        assert results[0].passed is True

    @pytest.mark.asyncio()
    async def test_allowlist_block_fails_closed_without_spawning(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(EVIDENCE_CMD_ALLOWLIST_ENV, "pytest")
        marker = tmp_path / "spawned.txt"
        code = f"open({str(marker)!r}, 'w').write('x')"
        results = await evaluate_evidence(f"cmd {_py(code)}", cwd=str(tmp_path))
        assert results[0].passed is False
        assert "命令不在白名单内" in results[0].detail
        assert EVIDENCE_CMD_ALLOWLIST_ENV in results[0].detail
        # fail-closed：未命中白名单时绝不启动子进程
        assert not marker.exists()

    @pytest.mark.asyncio()
    async def test_allowlist_prefix_match_allows(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv(EVIDENCE_CMD_ALLOWLIST_ENV, f'"{sys.executable}"')
        results = await evaluate_evidence(
            f"cmd {_py('print(1)')}", cwd=str(tmp_path)
        )
        assert results[0].passed is True

    def test_sanitized_env_strips_auth_token(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.services.goal_evidence import _sanitized_env

        monkeypatch.setenv("SAGE_LOCAL_AUTH_TOKEN", "unit-test-secret")
        monkeypatch.setenv("SAGE_SANITIZE_MARKER", "keep")
        env = _sanitized_env()
        assert "SAGE_LOCAL_AUTH_TOKEN" not in env
        assert env.get("SAGE_SANITIZE_MARKER") == "keep"

    @pytest.mark.asyncio()
    async def test_cmd_subprocess_does_not_inherit_auth_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("SAGE_LOCAL_AUTH_TOKEN", "unit-test-secret")
        code = (
            "import os, sys; "
            "print('has_token=' + str('SAGE_LOCAL_AUTH_TOKEN' in os.environ)); "
            "sys.exit(1)"
        )
        results = await evaluate_evidence(f"cmd {_py(code)}", cwd=str(tmp_path))
        assert results[0].passed is False
        assert "has_token=False" in results[0].detail
