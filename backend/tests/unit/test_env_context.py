# ruff: noqa: UP006, UP007, UP035, UP045 — release/win7 Python 3.8 兼容，保留 typing 注解
"""L5 环境上下文 + 技能清单注入（backend/chat/env_context.py）单元测试。"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.chat.env_context import (
    build_configuration_summary_block,
    build_environment_block,
    build_skills_block,
)

pytestmark = pytest.mark.unit


# ---- build_environment_block ----


def test_environment_block_contains_platform_date_workspace():
    block = build_environment_block(workspace_path="E:/tmp/ws")
    assert block.startswith("<environment>")
    assert "</environment>" in block
    assert "平台" in block
    assert "日期" in block
    assert "E:/tmp/ws" in block
    # 非 git 目录 → 无 Git 行
    assert "Git:" not in block


def test_environment_block_git_summary_with_repo(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    git("init")
    git("config", "user.email", "t@t")
    git("config", "user.name", "t")
    (repo / "a.py").write_text("x", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    (repo / "b.py").write_text("y", encoding="utf-8")  # 未提交变更

    block = build_environment_block(workspace_path=str(repo))
    assert "Git:" in block
    assert "1 个未提交变更" in block


def test_environment_block_non_repo_omits_git(tmp_path: Path):
    plain = tmp_path / "plain"
    plain.mkdir()
    block = build_environment_block(workspace_path=str(plain))
    assert "Git:" not in block


# ---- build_skills_block ----


def test_skills_block_lists_name_and_description(monkeypatch):
    fake_specs = [
        SimpleNamespace(name="summarize", description="总结长文档"),
        SimpleNamespace(name="translate", description="翻译文本"),
    ]

    class _FakeSingleton:
        def list_skills(self):
            return fake_specs

    import backend.adapters.out.skill.inproc as inproc_mod

    monkeypatch.setattr(inproc_mod, "get_singleton", lambda: _FakeSingleton())
    block = build_skills_block()
    assert block.startswith("<available-skills>")
    assert "- /summarize：总结长文档" in block
    assert "- /translate：翻译文本" in block


def test_skills_block_empty_when_no_skills(monkeypatch):
    class _FakeSingleton:
        def list_skills(self):
            return []

    import backend.adapters.out.skill.inproc as inproc_mod

    monkeypatch.setattr(inproc_mod, "get_singleton", lambda: _FakeSingleton())
    assert build_skills_block() == ""


def test_skills_block_fail_safe_on_registry_error(monkeypatch):
    def _boom():
        raise RuntimeError("registry down")

    import backend.adapters.out.skill.inproc as inproc_mod

    monkeypatch.setattr(inproc_mod, "get_singleton", _boom)
    assert build_skills_block() == ""


def test_skills_block_truncates_at_char_budget(monkeypatch):
    fake_specs = [
        SimpleNamespace(name=f"s{i}", description="x" * 200) for i in range(30)
    ]

    class _FakeSingleton:
        def list_skills(self):
            return fake_specs

    import backend.adapters.out.skill.inproc as inproc_mod

    monkeypatch.setattr(inproc_mod, "get_singleton", lambda: _FakeSingleton())
    block = build_skills_block()
    assert len(block) < 4000
    # P2-G: 超预算技能降级为 name-only，名称不再整条丢失
    assert "仅列出名称" in block
    for i in range(30):
        assert f"/s{i}" in block


# ---- build_configuration_summary_block (P119 Config Advisor) ----


def _patch_settings_repo(monkeypatch, payload):
    """Helper: monkeypatch SettingsRepository().get_json("app_settings") 返回 payload."""

    class _FakeRepo:
        def get_json(self, key):
            assert key == "app_settings"
            return payload

    # 拦截 env_context 内部的延迟 import: SettingsRepository 是在函数体内
    # from backend.data.settings_repo import SettingsRepository，因此直接 patch
    # 源模块的类即可。
    import backend.data.settings_repo as settings_mod

    monkeypatch.setattr(settings_mod, "SettingsRepository", _FakeRepo)
    # 让 env_mod 的延迟 import 走到被 monkeypatch 的源模块
    monkeypatch.setitem(
        __import__("sys").modules,
        "backend.data.settings_repo",
        settings_mod,
    )


def test_configuration_block_full_shape(monkeypatch):
    _patch_settings_repo(
        monkeypatch,
        {
            "orch": {
                "maxLaneIterations": 25,
                "maxSubagentIterations": 6,
                "maxConcurrentSubagents": 4,
                "maxRetries": 3,
            },
            "temperature": 0.7,
            "streaming": True,
            "autoMemory": True,
            "timezone": "Asia/Shanghai",
            "modelSelections": {
                "chat": {
                    "modelId": "claude-sonnet-4-6",
                    "providerId": "anthropic",
                },
            },
            # 故意放敏感字段，验证不会出现在输出里
            "endpoints": [
                {"id": "e1", "apiKey": "sk-SECRET-1234567890", "provider": "anthropic"},
            ],
        },
    )

    block = build_configuration_summary_block()
    assert block.startswith("<current-configuration>")
    assert block.endswith("</current-configuration>")
    # orch section
    assert "## Orchestration" in block
    assert "maxLaneIterations: 25" in block
    assert "maxRetries: 3" in block
    # general section
    assert "## General Settings" in block
    assert "temperature: 0.7" in block
    assert "timezone: Asia/Shanghai" in block
    # model selections
    assert "## Model Selections" in block
    assert "chat: claude-sonnet-4-6 (via anthropic)" in block
    # 脱敏验证：apiKey 绝对不能出现
    assert "sk-SECRET" not in block
    assert "apiKey" not in block
    assert "endpoints" not in block.lower() or "endpoints" not in block
    # 末尾提示语
    assert "仅在用户主动询问" in block


def test_configuration_block_omits_empty_sections(monkeypatch):
    # 只有 general 字段，没有 orch 也没有 modelSelections
    _patch_settings_repo(monkeypatch, {"temperature": 0.5, "streaming": False})
    block = build_configuration_summary_block()
    assert "## Orchestration" not in block
    assert "## Model Selections" not in block
    assert "## General Settings" in block
    assert "temperature: 0.5" in block


def test_configuration_block_empty_payload_still_lists_retry_defaults(monkeypatch):
    """空 payload 仍列出重试参数的生效值与来源。

    2026-11-03: 此前空 payload 直接返回空串，LLM 看不到任何重试参数，
    才会误判成"未显式设置"。现在恒定列出（标注"来源: 默认"）。
    """
    _patch_settings_repo(monkeypatch, {})
    block = build_configuration_summary_block()
    assert "llmRetryMaxAttempts: 5 (来源: 默认)" in block
    assert "llmRetryBaseDelayS: 2.0s (来源: 默认)" in block
    assert "llmRetryMaxDelayS: 60.0s (来源: 默认)" in block
    assert "llmRetryTotalBudgetS: 300.0s (来源: 默认)" in block


def test_configuration_block_none_payload_falls_back_to_retry_defaults(monkeypatch):
    """get_json 返回 None → 视为空 dict，重试参数仍列出。"""
    _patch_settings_repo(monkeypatch, None)
    block = build_configuration_summary_block()
    assert "llmRetryMaxAttempts: 5 (来源: 默认)" in block


def test_configuration_block_fail_safe_on_repo_error(monkeypatch):
    class _BoomRepo:
        def get_json(self, key):
            raise RuntimeError("database locked")

    import backend.data.settings_repo as settings_mod

    monkeypatch.setattr(settings_mod, "SettingsRepository", _BoomRepo)
    # fail-safe: 异常被捕获，返回空串，不抛
    assert build_configuration_summary_block() == ""


def test_configuration_block_model_selections_string_form(monkeypatch):
    # modelSelections 的 value 也可能是纯字符串（旧格式兼容）
    _patch_settings_repo(
        monkeypatch,
        {"modelSelections": {"chat": "gpt-4o"}},
    )
    block = build_configuration_summary_block()
    assert "chat: gpt-4o" in block


# ---- 2026-11-03: 重试参数可见性 + 来源标注 ----
#
# 回归点：`_GENERAL_KEYS` 白名单此前只含 llmRetryTotalBudgetS，LLM 看不到
# 用户已在设置页设定的另外三个键 → 结论成"未显式设置，回退到默认值"。


_RETRY_ENV_VARS = (
    "SAGE_LLM_RETRY_MAX_ATTEMPTS",
    "SAGE_LLM_RETRY_BASE_DELAY_S",
    "SAGE_LLM_RETRY_MAX_DELAY_S",
    "SAGE_LLM_RETRY_TOTAL_BUDGET_S",
    "SAGE_LLM_RETRY_STATUS_CODES",
)


class TestRetryConfigSummary:
    """2026-11-03 回归：重试参数必须在摘要里可见，并标注来源。"""

    @pytest.fixture(autouse=True)
    def _clean_retry_env(self, monkeypatch):
        for name in _RETRY_ENV_VARS:
            monkeypatch.delenv(name, raising=False)

    def test_retry_keys_always_visible_with_default_source(self, monkeypatch):
        """三个此前漏掉的重试键必须出现，且标明来自默认。"""
        _patch_settings_repo(monkeypatch, {})
        block = build_configuration_summary_block()
        assert "llmRetryMaxAttempts: 5 (来源: 默认)" in block
        assert "llmRetryBaseDelayS: 2.0s (来源: 默认)" in block
        assert "llmRetryMaxDelayS: 60.0s (来源: 默认)" in block
        # 2026-12-22: 额外可重试状态码默认 403 也须可见
        assert "llmRetryStatusCodes: 403 (来源: 默认)" in block

    def test_retry_keys_reflect_user_settings(self, monkeypatch):
        """用户在设置页设的值必须出现在摘要里，并标注"用户设置"。"""
        _patch_settings_repo(
            monkeypatch,
            {
                "llmRetryMaxAttempts": 8,
                "llmRetryBaseDelayS": 3.5,
                "llmRetryMaxDelayS": 90.0,
                "llmRetryTotalBudgetS": 420,
            },
        )
        block = build_configuration_summary_block()
        assert "llmRetryMaxAttempts: 8 (来源: 用户设置)" in block
        assert "llmRetryBaseDelayS: 3.5s (来源: 用户设置)" in block
        assert "llmRetryMaxDelayS: 90.0s (来源: 用户设置)" in block
        assert "llmRetryTotalBudgetS: 420.0s (来源: 用户设置)" in block

    def test_retry_status_codes_reflect_user_settings(self, monkeypatch):
        """2026-12-22: 用户勾选的额外重试状态码须列出并标注来源。"""
        _patch_settings_repo(monkeypatch, {"llmRetryStatusCodes": [400, 403]})
        block = build_configuration_summary_block()
        assert "llmRetryStatusCodes: 400,403 (来源: 用户设置)" in block

    def test_retry_status_codes_empty_renders_none(self, monkeypatch):
        _patch_settings_repo(monkeypatch, {"llmRetryStatusCodes": []})
        block = build_configuration_summary_block()
        assert "llmRetryStatusCodes: 无 (来源: 用户设置)" in block

    def test_retry_key_source_env(self, monkeypatch):
        """env 覆盖时标注"环境变量"，LLM 能看出值并非用户所设。"""
        _patch_settings_repo(monkeypatch, {"llmRetryMaxAttempts": 8})
        monkeypatch.setenv("SAGE_LLM_RETRY_MAX_ATTEMPTS", "20")
        block = build_configuration_summary_block()
        assert "llmRetryMaxAttempts: 20 (来源: 环境变量)" in block

    def test_retry_summary_matches_runtime_resolver(self, monkeypatch):
        """摘要里的值必须与运行时解析结果一致（同源，避免两处口径分叉）。"""
        from backend.core.retry_defaults import resolve_retry_settings

        payload = {"llmRetryMaxAttempts": 8, "llmRetryMaxDelayS": 90.0}
        _patch_settings_repo(monkeypatch, payload)
        block = build_configuration_summary_block()
        resolved = resolve_retry_settings(payload)
        assert f"llmRetryMaxAttempts: {resolved.max_attempts}" in block
        assert f"llmRetryMaxDelayS: {resolved.max_delay_s}s" in block

    def test_retry_summary_failure_does_not_break_block(self, monkeypatch):
        """重试参数解析异常不得让整个配置块消失。"""
        _patch_settings_repo(monkeypatch, {"temperature": 0.5})

        def _boom(*_args, **_kwargs):
            raise RuntimeError("boom")

        monkeypatch.setattr("backend.core.retry_defaults.resolve_retry_settings", _boom)
        block = build_configuration_summary_block()
        assert "temperature: 0.5" in block
