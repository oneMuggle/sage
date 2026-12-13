"""Agentic 修复提示词与复检摘要测试。"""
from __future__ import annotations

from backend.cli.console_repair import build_repair_prompt, summarize_before_after
from backend.cli.doctor import CheckResult, Severity


def _check(name, severity, message="msg", hint=None):
    return CheckResult(name=name, severity=severity, message=message, fix_hint=hint)


def test_prompt_includes_symptom_and_non_info_checks():
    results = [
        _check("port_backend", Severity.CRITICAL, "端口被占用", "结束孤儿进程"),
        _check("llm_config", Severity.WARN, "缺少 apiKey", "配置端点"),
        _check("disk_space", Severity.INFO, "空间充足"),
    ]
    prompt = build_repair_prompt(results, symptom="界面白屏")

    assert "用户症状：界面白屏" in prompt
    assert "CRITICAL 1" in prompt
    assert "WARN 1" in prompt
    assert "port_backend: 端口被占用" in prompt
    assert "修复提示: 结束孤儿进程" in prompt
    assert "llm_config: 缺少 apiKey" in prompt
    assert "disk_space" not in prompt  # INFO 只计数不列名
    assert "可用的已注册安全动作" in prompt
    assert "不要自行执行破坏性命令" in prompt


def test_prompt_scrubs_secrets():
    results = [
        _check(
            "llm_config",
            Severity.WARN,
            "api_key=sk-super-secret-123456",
            "Bearer token-abcdef",
        )
    ]
    prompt = build_repair_prompt(results)
    assert "sk-super-secret" not in prompt
    assert "token-abcdef" not in prompt
    assert "***" in prompt


def test_prompt_limits_items():
    results = [_check(f"check_{index}", Severity.WARN) for index in range(20)]
    prompt = build_repair_prompt(results, max_items=5)
    assert "另有 15 项" in prompt


def test_summary_reports_resolved_and_remaining():
    before = [
        _check("conda_env", Severity.CRITICAL),
        _check("log_dir_size", Severity.WARN),
        _check("disk_space", Severity.INFO),
    ]
    after = [
        _check("conda_env", Severity.INFO),
        _check("log_dir_size", Severity.WARN),
        _check("disk_space", Severity.INFO),
    ]
    summary = summarize_before_after(before, after)
    assert "CRITICAL 1→0" in summary
    assert "WARN 1→1" in summary
    assert "已消失: conda_env" in summary
    assert "仍存在: log_dir_size" in summary


def test_summary_when_clean():
    before = [_check("disk_space", Severity.INFO)]
    after = [_check("disk_space", Severity.INFO)]
    summary = summarize_before_after(before, after)
    assert "未发现需要处理的问题" in summary
