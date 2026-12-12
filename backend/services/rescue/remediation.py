"""doctor 检查 → 可执行修复动作注册表（Console 智能修复引擎）。

与 ``backend/cli/checks/*`` 解耦：检查实现只产生 :class:`CheckResult`，
本模块按检查名注册修复动作，供 ``sage doctor --fix`` / ``/doctor fix`` 使用。

安全边界：

- 每个动作声明 ``risk`` 与 ``requires_confirm``；
- 执行前由调用方逐项确认（``--yes`` 仅供脚本）；
- 执行后写 ``diagnostics/rescue-actions.jsonl`` 审计；
- 无法安全自动处理的检查（conda 环境、缺依赖、构建产物）只返回提示。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.cli.doctor import CheckResult, Severity

REQUIRED_CONFIG_FIELDS = ("version",)
TRUNCATE_LOG_MAX_MB = 10


@dataclass(frozen=True)
class Remediation:
    """一个可执行的修复动作。"""

    check_name: str
    description: str
    risk: str  # low | data | system
    requires_confirm: bool
    apply: Callable[[CheckResult], Dict[str, Any]]


def _resolve_user_data_dir(user_data_dir: Optional[Path]) -> Path:
    if user_data_dir is not None:
        return Path(user_data_dir)
    from backend.services.rescue.paths import resolve_user_data_dir

    return resolve_user_data_dir()


def _record_audit(user_data_dir: Path, entry: Dict[str, Any]) -> None:
    from backend.services.rescue.paths import rescue_actions_log

    path = rescue_actions_log(user_data_dir)
    payload = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, ensure_ascii=False) + "\n")
    except OSError:
        # 审计失败不阻断修复动作本身。
        pass


def quarantine_broken_configs(user_data_dir: Path) -> Dict[str, Any]:
    """把损坏/缺必填字段的 config/*.json 移入 backups/quarantine/。"""
    config_dir = user_data_dir / "config"
    if not config_dir.is_dir():
        return {"action": "quarantine_broken_configs", "ok": True, "quarantined": []}

    quarantine_dir = user_data_dir / "backups" / "quarantine"
    quarantine_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime())

    quarantined: List[Dict[str, str]] = []
    for path in sorted(config_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            missing = [field for field in REQUIRED_CONFIG_FIELDS if field not in data]
        except (json.JSONDecodeError, OSError, UnicodeDecodeError, TypeError) as exc:
            reason = type(exc).__name__
        else:
            if not missing:
                continue
            reason = f"missing:{','.join(missing)}"

        target = quarantine_dir / f"{path.stem}-{stamp}{path.suffix}"
        try:
            path.replace(target)
            quarantined.append({"file": path.name, "moved_to": str(target), "reason": reason})
        except OSError as exc:
            quarantined.append({"file": path.name, "reason": f"{reason}; move_failed:{exc}"})

    ok = all("moved_to" in item for item in quarantined)
    return {
        "action": "quarantine_broken_configs",
        "ok": ok,
        "quarantined": quarantined,
    }


def ensure_user_data_dir(user_data_dir: Path) -> Dict[str, Any]:
    """确保用户数据目录存在且可写（``sqlite_writable`` 的最小修复）。"""
    base = Path(user_data_dir)
    if base.exists() and not base.is_dir():
        return {"action": "ensure_user_data_dir", "ok": False, "error": "路径被文件占用"}
    if not base.exists():
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"action": "ensure_user_data_dir", "ok": False, "error": str(exc)}
        return {"action": "ensure_user_data_dir", "ok": True, "created": str(base)}

    try:
        fd, probe = tempfile.mkstemp(dir=str(base), prefix=".sage-probe-")
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        return {
            "action": "ensure_user_data_dir",
            "ok": False,
            "unsupported": True,
            "error": f"目录不可写：{exc}",
        }
    return {"action": "ensure_user_data_dir", "ok": True, "created": None}


def _kill_orphan(port: Optional[int]) -> Dict[str, Any]:
    from backend.services.rescue import repair

    return repair.kill_orphan_backend(port=port, confirm=True)


def _truncate_logs(user_data_dir: Path) -> Dict[str, Any]:
    from backend.services.rescue import repair

    result = repair.truncate_logs(
        user_data_dir=user_data_dir, max_mb=TRUNCATE_LOG_MAX_MB
    )
    return {"ok": True, **result}


def build_registry(
    *,
    user_data_dir: Optional[Path] = None,
    port: Optional[int] = None,
    start_backend: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Remediation]:
    """构造当前可用的修复动作表。"""
    base = _resolve_user_data_dir(user_data_dir)
    registry: Dict[str, Remediation] = {
        "port_backend": Remediation(
            check_name="port_backend",
            description="结束占用后端端口的孤儿进程",
            risk="system",
            requires_confirm=True,
            apply=lambda _result: _kill_orphan(port),
        ),
        "log_dir_size": Remediation(
            check_name="log_dir_size",
            description=f"备份并截断超过 {TRUNCATE_LOG_MAX_MB} MB 的日志",
            risk="data",
            requires_confirm=True,
            apply=lambda _result: _truncate_logs(base),
        ),
        "config_integrity": Remediation(
            check_name="config_integrity",
            description="把损坏的配置文件移入 backups/quarantine/",
            risk="data",
            requires_confirm=True,
            apply=lambda _result: quarantine_broken_configs(base),
        ),
        "sqlite_writable": Remediation(
            check_name="sqlite_writable",
            description="创建缺失的用户数据目录并验证可写",
            risk="low",
            requires_confirm=False,
            apply=lambda _result: ensure_user_data_dir(base),
        ),
    }
    if start_backend is not None:
        registry["backend_health"] = Remediation(
            check_name="backend_health",
            description="启动本地 headless 后端",
            risk="low",
            requires_confirm=False,
            apply=lambda _result: start_backend(),
        )
    return registry


def actionable(
    results: List[CheckResult],
    registry: Dict[str, Remediation],
) -> List[Tuple[CheckResult, Remediation]]:
    """筛出「非 INFO 且有注册动作」的检查结果。"""
    entries: List[Tuple[CheckResult, Remediation]] = []
    for result in results:
        if result.severity == Severity.INFO:
            continue
        remediation = registry.get(result.name)
        if remediation is not None:
            entries.append((result, remediation))
    return entries


def execute(
    entry: Tuple[CheckResult, Remediation],
    *,
    user_data_dir: Optional[Path] = None,
    dry_run: bool = False,
    confirm: Optional[Callable[[str], bool]] = None,
    yes: bool = False,
) -> Dict[str, Any]:
    """执行（或预演）一个修复动作，返回结构化结果并写审计。"""
    result, remediation = entry
    base = _resolve_user_data_dir(user_data_dir)
    plan = {
        "check": result.name,
        "description": remediation.description,
        "risk": remediation.risk,
    }

    if dry_run:
        return {"ok": True, "dry_run": True, **plan}

    if remediation.requires_confirm and not yes:
        prompt = f"{remediation.description}（{result.name}）"
        approved = bool(confirm and confirm(prompt))
        if not approved:
            payload = {"ok": False, "skipped": True, **plan}
            _record_audit(base, {"action": "console_fix_skipped", **payload})
            return payload

    try:
        outcome = remediation.apply(result) or {}
    except Exception as exc:  # noqa: BLE001 — CLI 顶层：任何异常转成结构化失败
        outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    ok = bool(
        outcome.get("ok", True)
        and not outcome.get("error")
        and not outcome.get("unsupported")
    )
    payload = {"ok": ok, **plan, "result": outcome}
    _record_audit(base, {"action": "console_fix", **payload})
    return payload
