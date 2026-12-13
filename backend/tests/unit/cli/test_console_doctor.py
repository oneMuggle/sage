"""doctor 自检 + 修复编排测试（fake doctor/remediation）。"""
from __future__ import annotations

import io
import json

from backend.cli import doctor as doctor_mod
from backend.cli.console_doctor import explain_results, run_doctor_with_fix
from backend.cli.doctor import CheckResult, Severity
from backend.services.rescue import remediation


def _check(name="demo", severity=Severity.WARN):
    return CheckResult(name=name, severity=severity, message="msg", fix_hint="hint")


def _patch_doctor(monkeypatch, results, exit_code=1):
    monkeypatch.setattr(doctor_mod, "_import_all_checks", lambda: None)
    monkeypatch.setattr(doctor_mod, "ALL_CHECKS", ["Fake"])
    monkeypatch.setattr(doctor_mod, "_run_one", lambda cls: results[0])
    monkeypatch.setattr(
        doctor_mod,
        "_format_text",
        lambda rs: "REPORT:" + ",".join(result.name for result in rs),
    )
    monkeypatch.setattr(
        doctor_mod,
        "_format_json",
        lambda rs: json.dumps([result.to_dict() for result in rs], ensure_ascii=False),
    )
    monkeypatch.setattr(doctor_mod, "_exit_code", lambda rs: exit_code)
    monkeypatch.setattr(
        doctor_mod,
        "_summarize",
        lambda rs: {"critical": 0, "warn": 1, "info": 0},
    )


def test_report_only(monkeypatch):
    _patch_doctor(monkeypatch, [_check()])
    out = io.StringIO()
    code = run_doctor_with_fix(out=out)
    assert code == 1
    assert "REPORT:demo" in out.getvalue()


def test_report_json(monkeypatch):
    _patch_doctor(monkeypatch, [_check()])
    out = io.StringIO()
    code = run_doctor_with_fix(as_json=True, out=out)
    assert code == 1
    payload = json.loads(out.getvalue())
    assert payload[0]["name"] == "demo"


def test_dry_run_does_not_execute(monkeypatch):
    _patch_doctor(monkeypatch, [_check()])
    fake = remediation.Remediation(
        "demo", "修复演示", "low", False, lambda result: {"ok": True}
    )
    monkeypatch.setattr(remediation, "build_registry", lambda **kwargs: {"demo": fake})
    calls = []
    monkeypatch.setattr(
        remediation,
        "execute",
        lambda entry, **kwargs: calls.append(entry) or {"ok": True},
    )
    out = io.StringIO()
    code = run_doctor_with_fix(dry_run=True, out=out)
    assert code == 1
    assert calls == []
    assert "未执行" in out.getvalue()
    assert "修复演示" in out.getvalue()


def test_fix_executes_and_rechecks(monkeypatch):
    _patch_doctor(monkeypatch, [_check()], exit_code=0)
    fake = remediation.Remediation(
        "demo", "修复演示", "low", False, lambda result: {"ok": True}
    )
    monkeypatch.setattr(remediation, "build_registry", lambda **kwargs: {"demo": fake})
    calls = []
    monkeypatch.setattr(
        remediation,
        "execute",
        lambda entry, **kwargs: calls.append(entry)
        or {"ok": True, "check": "demo", "description": "修复演示"},
    )
    out = io.StringIO()
    code = run_doctor_with_fix(fix=True, out=out)
    assert code == 0
    assert len(calls) == 1
    assert "复检" in out.getvalue()
    assert "✓ demo" in out.getvalue()


def test_fix_json_output(monkeypatch):
    _patch_doctor(monkeypatch, [_check()], exit_code=0)
    fake = remediation.Remediation(
        "demo", "修复演示", "low", False, lambda result: {"ok": True}
    )
    monkeypatch.setattr(remediation, "build_registry", lambda **kwargs: {"demo": fake})
    monkeypatch.setattr(
        remediation,
        "execute",
        lambda entry, **kwargs: {"ok": True, "check": "demo", "description": "修复演示"},
    )
    out = io.StringIO()
    code = run_doctor_with_fix(fix=True, as_json=True, out=out)
    assert code == 0
    payload = json.loads(out.getvalue())
    assert payload["actions"][0]["check"] == "demo"
    assert payload["checks"][0]["name"] == "demo"


def test_no_actionable_items(monkeypatch):
    _patch_doctor(monkeypatch, [_check()])
    monkeypatch.setattr(remediation, "build_registry", lambda **kwargs: {})
    out = io.StringIO()
    run_doctor_with_fix(fix=True, out=out)
    assert "（无）" in out.getvalue()


def test_explain_results_prioritizes_critical_and_orders_advice():
    heavy = CheckResult("heavy_deps", Severity.CRITICAL, "缺依赖", "pip install")
    conda = CheckResult("conda_env", Severity.WARN, "环境不对", "conda activate")
    text = explain_results([conda, heavy])

    assert "CRITICAL（阻塞功能，优先处理）" in text
    assert "WARN（建议处理）" in text
    assert "1. heavy_deps" in text
    assert "2. conda_env" in text


def test_explain_results_no_problems():
    text = explain_results([_check(severity=Severity.INFO)])
    assert "没有需要立即处理的问题" in text
    assert "（无）" in text


def test_run_explain_prints_explanation(monkeypatch):
    _patch_doctor(monkeypatch, [_check("conda_env", Severity.WARN)])
    out = io.StringIO()
    code = run_doctor_with_fix(explain=True, out=out)
    assert code == 1
    text = out.getvalue()
    assert "诊断解释" in text
    assert "建议处理顺序" in text
    assert "conda_env" in text
