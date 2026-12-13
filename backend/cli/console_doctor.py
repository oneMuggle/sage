# ruff: noqa: T201
"""doctor 自检 + 修复编排（Console 与 REPL 共用）。"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Optional, TextIO

_ADVICE_ORDER = (
    "conda_env",
    "py_version_match",
    "heavy_deps",
    "sqlite_writable",
    "port_backend",
    "backend_health",
    "llm_config",
    "config_integrity",
    "log_dir_size",
    "mcp_servers",
    "frontend_dist",
    "security_software",
)

_ADVICE = {
    "conda_env": "切换到 Sage 专用 conda 环境后再启动后端。",
    "py_version_match": "使用与分支匹配的 Python（main 3.10 / win7 3.8）。",
    "heavy_deps": "安装后端依赖：pip install -r backend/requirements.txt。",
    "sqlite_writable": "修复用户数据目录权限，或设置可写的 SAGE_USER_DATA_DIR。",
    "port_backend": "结束后端端口上的孤儿进程，或改用其他端口。",
    "backend_health": "启动 headless 后端（sage serve / sage）。",
    "llm_config": "在 Sage 设置中配置至少一个带 apiKey 的模型端点。",
    "config_integrity": "损坏的配置会被隔离并在下次启动重建（sage doctor --fix）。",
    "log_dir_size": "清理/截断超大日志，避免占满磁盘（sage doctor --fix）。",
    "mcp_servers": "修正 MCP server 的 command 路径，或禁用已迁移的 server。",
    "frontend_dist": "在源码目录执行 npm run build 生成前端产物。",
    "security_software": "如被安全软件拦截，使用 sage rescue 的 security / allowlist 功能。",
}


def explain_results(results: List[Any]) -> str:
    """把 doctor 结果转成人类可读的分组解释与有序处理建议。"""
    from backend.cli.doctor import Severity

    critical = [result for result in results if result.severity == Severity.CRITICAL]
    warn = [result for result in results if result.severity == Severity.WARN]
    info = [result for result in results if result.severity == Severity.INFO]

    lines = [
        "诊断解释：",
        f"- 共检查 {len(results)} 项：CRITICAL {len(critical)}、WARN {len(warn)}、"
        f"INFO {len(info)}。",
    ]
    for title, items in (
        ("CRITICAL（阻塞功能，优先处理）", critical),
        ("WARN（建议处理）", warn),
    ):
        if not items:
            continue
        lines.append(f"{title}：")
        for result in items:
            lines.append(f"  - {result.name}: {result.message}")
            if result.fix_hint:
                lines.append(f"    提示: {result.fix_hint}")
    if not critical and not warn:
        lines.append("- 没有需要立即处理的问题。")

    ordered = [
        result
        for result in sorted(
            [result for result in results if result.severity != Severity.INFO],
            key=lambda result: (
                0 if result.severity == Severity.CRITICAL else 1,
                _ADVICE_ORDER.index(result.name)
                if result.name in _ADVICE_ORDER
                else 99,
            ),
        )
        if result.name in _ADVICE
    ]
    lines.append("建议处理顺序：")
    if not ordered:
        lines.append("  （无）")
    else:
        for index, result in enumerate(ordered, start=1):
            lines.append(f"  {index}. {result.name}: {_ADVICE[result.name]}")
    return "\n".join(lines)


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
    explain: bool = False,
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
    explanation = explain_results(results) if explain else None
    if not (fix or dry_run):
        if as_json:
            raw = doctor_mod._format_json(results)
            if explanation:
                try:
                    report = json.loads(raw)
                except json.JSONDecodeError:
                    emit(raw)
                    emit(explanation)
                    return doctor_mod._exit_code(results)
                emit(
                    json.dumps(
                        {"report": report, "explanation": explanation},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                emit(raw)
        else:
            emit(doctor_mod._format_text(results))
            if explanation:
                emit("")
                emit(explanation)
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
    final_explanation = explain_results(final_results) if explain else None
    if as_json:
        payload = {
            "actions": outcomes,
            "checks": [result.to_dict() for result in final_results],
            "summary": doctor_mod._summarize(final_results),
        }
        if final_explanation:
            payload["explanation"] = final_explanation
        emit(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        emit("")
        emit("复检：")
        emit(doctor_mod._format_text(final_results))
        if final_explanation:
            emit("")
            emit(final_explanation)
    return doctor_mod._exit_code(final_results)
