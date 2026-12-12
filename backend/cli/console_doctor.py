# ruff: noqa: T201
"""doctor 自检 + 修复编排（Console 与 REPL 共用）。"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Optional, TextIO


def _default_confirm(prompt: str) -> bool:
    """交互终端逐项确认；非 TTY 默认拒绝（fail-closed）。"""
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{prompt} [y/N]: ").strip().lower()
    except (EOFError, KeyboardInterrupt, OSError):
        print()
        return False
    return answer in ("y", "yes", "是")


def run_doctor_with_fix(
    *,
    fix: bool = False,
    dry_run: bool = False,
    yes: bool = False,
    as_json: bool = False,
    out: Optional[TextIO] = None,
    confirm: Optional[Callable[[str], bool]] = None,
    start_backend: Optional[Callable[[], Dict[str, Any]]] = None,
    port: Optional[int] = None,
) -> int:
    """运行 doctor；可选执行已注册的安全修复并复检。

    返回与 ``backend.cli.doctor`` 一致的退出码（0/1/2）。
    """
    from backend.cli import doctor as doctor_mod
    from backend.services.rescue import remediation

    stream = out or sys.stdout

    def emit(text: str = "") -> None:
        print(text, file=stream)

    def collect() -> List[Any]:
        doctor_mod._import_all_checks()
        return [doctor_mod._run_one(cls) for cls in doctor_mod.ALL_CHECKS]

    results = collect()
    if not (fix or dry_run):
        if as_json:
            emit(doctor_mod._format_json(results))
        else:
            emit(doctor_mod._format_text(results))
        return doctor_mod._exit_code(results)

    registry = remediation.build_registry(port=port, start_backend=start_backend)
    entries = remediation.actionable(results, registry)

    if dry_run:
        if as_json:
            payload = {
                "actions": [
                    {
                        "check": result.name,
                        "description": remediation_item.description,
                        "risk": remediation_item.risk,
                        "requires_confirm": remediation_item.requires_confirm,
                    }
                    for result, remediation_item in entries
                ]
            }
            emit(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            emit(doctor_mod._format_text(results))
            emit("")
            emit("可自动修复项（--dry-run，未执行）：")
            if not entries:
                emit("  （无）")
            for result, remediation_item in entries:
                emit(
                    f"  - {result.name}: {remediation_item.description}"
                    f"（风险 {remediation_item.risk}）"
                )
        return doctor_mod._exit_code(results)

    if not as_json:
        emit(doctor_mod._format_text(results))
        emit("")
        emit("可自动修复项：")
        if not entries:
            emit("  （无）")

    confirm_fn = confirm or _default_confirm
    outcomes: List[Dict[str, Any]] = []
    for entry in entries:
        outcome = remediation.execute(
            entry, dry_run=False, confirm=confirm_fn, yes=yes
        )
        outcomes.append(outcome)
        if not as_json:
            if outcome.get("ok"):
                mark = "✓"
            elif outcome.get("skipped"):
                mark = "跳过"
            else:
                mark = "✗"
            emit(
                f"  {mark} {outcome.get('check')}: "
                f"{outcome.get('description', '')}"
            )
            detail = outcome.get("result") or {}
            if detail and not detail.get("ok", True):
                emit(f"      {json.dumps(detail, ensure_ascii=False)}")

    final_results = collect()
    if as_json:
        emit(
            json.dumps(
                {
                    "actions": outcomes,
                    "checks": [result.to_dict() for result in final_results],
                    "summary": doctor_mod._summarize(final_results),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        emit("")
        emit("复检：")
        emit(doctor_mod._format_text(final_results))
    return doctor_mod._exit_code(final_results)
