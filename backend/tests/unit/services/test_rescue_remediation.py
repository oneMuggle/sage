"""修复动作注册表测试。"""
from __future__ import annotations

import json

from backend.cli.doctor import CheckResult, Severity
from backend.services.rescue import remediation


def _result(name: str, severity: Severity = Severity.WARN) -> CheckResult:
    return CheckResult(name=name, severity=severity, message="测试")


def _remediation(**overrides):
    defaults = {
        "check_name": "demo",
        "description": "演示动作",
        "risk": "low",
        "requires_confirm": False,
        "apply": lambda _result: {"ok": True},
    }
    defaults.update(overrides)
    return remediation.Remediation(**defaults)


def test_actionable_filters_info_and_unregistered():
    registry = {"port_backend": _remediation(check_name="port_backend")}
    entries = remediation.actionable(
        [
            _result("port_backend"),
            _result("unknown"),
            _result("port_backend", Severity.INFO),
        ],
        registry,
    )
    assert len(entries) == 1
    assert entries[0][0].name == "port_backend"


def test_execute_dry_run_does_not_apply(tmp_path):
    calls = []

    def apply(result):
        calls.append(result)
        return {"ok": True}

    entry = (_result("demo"), _remediation(apply=apply))
    outcome = remediation.execute(entry, user_data_dir=tmp_path, dry_run=True)
    assert outcome["dry_run"] is True
    assert outcome["ok"] is True
    assert calls == []


def test_execute_requires_confirmation(tmp_path):
    calls = []
    entry = (
        _result("demo"),
        _remediation(requires_confirm=True, apply=lambda r: calls.append(r) or {"ok": True}),
    )
    declined = remediation.execute(entry, user_data_dir=tmp_path, confirm=lambda _: False)
    assert declined["skipped"] is True
    assert declined["ok"] is False
    assert calls == []

    approved = remediation.execute(entry, user_data_dir=tmp_path, confirm=lambda _: True)
    assert approved["ok"] is True
    assert len(calls) == 1


def test_execute_yes_skips_confirmation(tmp_path):
    calls = []
    entry = (
        _result("demo"),
        _remediation(requires_confirm=True, apply=lambda r: calls.append(r) or {"ok": True}),
    )
    outcome = remediation.execute(entry, user_data_dir=tmp_path, yes=True)
    assert outcome["ok"] is True
    assert len(calls) == 1


def test_execute_catches_exceptions(tmp_path):
    def boom(_result):
        raise RuntimeError("boom")

    entry = (_result("demo"), _remediation(apply=boom))
    outcome = remediation.execute(entry, user_data_dir=tmp_path)
    assert outcome["ok"] is False
    assert "RuntimeError: boom" in outcome["result"]["error"]


def test_execute_treats_unsupported_as_failure(tmp_path):
    entry = (
        _result("demo"),
        _remediation(apply=lambda _result: {"unsupported": True}),
    )
    outcome = remediation.execute(entry, user_data_dir=tmp_path)
    assert outcome["ok"] is False


def test_quarantine_broken_configs(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "ok.json").write_text('{"version": 1}', encoding="utf-8")
    (config_dir / "bad.json").write_text("{not json", encoding="utf-8")
    (config_dir / "missing.json").write_text('{"foo": 1}', encoding="utf-8")

    outcome = remediation.quarantine_broken_configs(tmp_path)

    assert outcome["ok"] is True
    assert (config_dir / "ok.json").exists()
    assert not (config_dir / "bad.json").exists()
    assert not (config_dir / "missing.json").exists()
    quarantined = {item["file"] for item in outcome["quarantined"]}
    assert quarantined == {"bad.json", "missing.json"}
    backup_files = list((tmp_path / "backups" / "quarantine").glob("*.json"))
    assert len(backup_files) == 2


def test_quarantine_without_config_dir_is_noop(tmp_path):
    outcome = remediation.quarantine_broken_configs(tmp_path)
    assert outcome == {
        "action": "quarantine_broken_configs",
        "ok": True,
        "quarantined": [],
    }


def test_ensure_user_data_dir_creates_missing(tmp_path):
    target = tmp_path / "nested" / "sage"
    outcome = remediation.ensure_user_data_dir(target)
    assert outcome["ok"] is True
    assert target.is_dir()


def test_ensure_user_data_dir_rejects_file(tmp_path):
    target = tmp_path / "occupied"
    target.write_text("x", encoding="utf-8")
    outcome = remediation.ensure_user_data_dir(target)
    assert outcome["ok"] is False


def test_ensure_user_data_dir_existing_writable(tmp_path):
    outcome = remediation.ensure_user_data_dir(tmp_path)
    assert outcome["ok"] is True
    assert outcome["created"] is None


def test_build_registry_default_and_with_backend_starter(tmp_path):
    registry = remediation.build_registry(user_data_dir=tmp_path)
    assert set(registry) == {
        "port_backend",
        "log_dir_size",
        "config_integrity",
        "sqlite_writable",
    }

    registry = remediation.build_registry(
        user_data_dir=tmp_path, start_backend=lambda: {"ok": True, "port": 8765}
    )
    assert "backend_health" in registry


def test_execute_writes_audit_jsonl(tmp_path):
    entry = (_result("demo"), _remediation())
    remediation.execute(entry, user_data_dir=tmp_path)

    audit = tmp_path / "diagnostics" / "rescue-actions.jsonl"
    assert audit.is_file()
    lines = audit.read_text(encoding="utf-8").strip().splitlines()
    payload = json.loads(lines[-1])
    assert payload["action"] == "console_fix"
    assert payload["check"] == "demo"
    assert payload["ts"].endswith("Z")
