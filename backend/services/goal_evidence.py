# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""G20：外部证据验收契约评估器。

``GoalContract.evidence`` 声明「完成前必须存在的外部证据」，每行一条：

- ``file <glob>``：相对 cwd 的 glob（支持 ``**``）至少命中一个文件；
- ``cmd <command>``：在 cwd（缺省进程 cwd）执行 shell 命令，退出码 0 为通过；
- 其他非空行：advisory（无法机器判定，只透传提示，不阻断）。

设计约束：
- **永不抛错**：任何解析 / IO / 子进程异常收口为失败结果（fail-closed，
  宁可多一轮也不放行未验证的完成）；
- **输出有界**：命令失败详情截到 ``MAX_EVIDENCE_TAIL_CHARS``；
- **无状态**：重试 / 熔断由 GoalService 复用 P1 的 gap_fingerprint 通道。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

#: 单个目标最多解析的证据要求条数（防 prompt / 执行注入过量）。
MAX_EVIDENCE_REQUIREMENTS = 10
#: 单条 cmd 证据的默认超时（秒）。
DEFAULT_EVIDENCE_CMD_TIMEOUT_SECONDS = 60.0
#: 失败详情保留的命令输出尾部字符数。
MAX_EVIDENCE_TAIL_CHARS = 500
#: 单条 requirement 原文最长（防止巨型行）。
MAX_REQUIREMENT_CHARS = 300


@dataclass
class EvidenceResult:
    """单条证据要求的评估结果。"""

    requirement: str
    kind: str          # "file" | "cmd" | "manual"
    passed: bool
    detail: str = ""
    advisory: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """转换为字典（轮次账本 / API 序列化用）。"""
        return {
            "requirement": self.requirement,
            "kind": self.kind,
            "passed": self.passed,
            "detail": self.detail,
            "advisory": self.advisory,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> EvidenceResult:
        """从字典创建。"""
        return cls(
            requirement=str(data.get("requirement") or ""),
            kind=str(data.get("kind") or "manual"),
            passed=bool(data.get("passed", False)),
            detail=str(data.get("detail") or ""),
            advisory=bool(data.get("advisory", False)),
        )


def parse_evidence_requirements(text: Optional[str]) -> List[Dict[str, str]]:
    """逐行解析契约 evidence 文本为要求列表。空 / 非字符串 → []。"""
    if not text or not isinstance(text, str):
        return []
    items: List[Dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        line = line[:MAX_REQUIREMENT_CHARS]
        lowered = line.lower()
        if lowered.startswith("file "):
            target = line[5:].strip()
            if target:
                items.append(
                    {"requirement": line, "kind": "file", "target": target}
                )
        elif lowered.startswith("cmd "):
            target = line[4:].strip()
            if target:
                items.append(
                    {"requirement": line, "kind": "cmd", "target": target}
                )
        else:
            items.append({"requirement": line, "kind": "manual", "target": ""})
        if len(items) >= MAX_EVIDENCE_REQUIREMENTS:
            break
    return items


def _evaluate_file(req: Dict[str, str], cwd: Optional[str]) -> EvidenceResult:
    """file 要求：glob 在 cwd 下至少命中一个文件。"""
    target = req["target"]
    base = Path(cwd) if cwd else Path()
    try:
        expanded = Path(target).expanduser()
        if expanded.is_absolute():
            anchor = Path(expanded.anchor)
            pattern = expanded.relative_to(anchor)
        else:
            anchor = base
            pattern = expanded
        matched = list(anchor.glob(str(pattern)))
        if matched:
            return EvidenceResult(
                requirement=req["requirement"],
                kind="file",
                passed=True,
                detail=f"命中 {len(matched)} 项",
            )
        return EvidenceResult(
            requirement=req["requirement"],
            kind="file",
            passed=False,
            detail=f"文件尚未生成：{target}",
        )
    except Exception as exc:  # noqa: BLE001 — 证据评估器绝不抛错
        return EvidenceResult(
            requirement=req["requirement"],
            kind="file",
            passed=False,
            detail=f"文件检查失败：{type(exc).__name__}: {exc}",
        )


async def _evaluate_cmd(
    req: Dict[str, str],
    cwd: Optional[str],
    timeout: float,
) -> EvidenceResult:
    """cmd 要求：shell 命令退出码 0 为通过。"""
    target = req["target"]
    started = time.monotonic()

    def _result(passed: bool, detail: str) -> EvidenceResult:
        return EvidenceResult(
            requirement=req["requirement"],
            kind="cmd",
            passed=passed,
            detail=detail,
        )

    try:
        proc = await asyncio.create_subprocess_shell(
            target,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=cwd,
        )
    except Exception as exc:  # noqa: BLE001 — 证据评估器绝不抛错
        return _result(False, f"命令启动失败：{type(exc).__name__}: {exc}")

    timed_out = False
    stdout = b""
    try:
        stdout, _ = await asyncio.wait_for(
            proc.communicate(), timeout=timeout
        )
    except asyncio.TimeoutError:  # noqa: UP041 — py3.10 需 asyncio 别名
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(Exception):
            stdout, _ = await proc.communicate()

    text = (stdout or b"").decode("utf-8", errors="replace")
    if timed_out:
        return _result(False, f"命令超时（{timeout:g}s）")
    if proc.returncode == 0:
        duration = time.monotonic() - started
        return _result(True, f"退出码 0（{duration:.1f}s）")
    tail = text[-MAX_EVIDENCE_TAIL_CHARS:].strip()
    detail = f"退出码 {proc.returncode}"
    if tail:
        detail += f"：{tail}"
    return _result(False, detail)


async def evaluate_evidence(
    text: Optional[str],
    cwd: Optional[str] = None,
    timeout_seconds: float = DEFAULT_EVIDENCE_CMD_TIMEOUT_SECONDS,
) -> List[EvidenceResult]:
    """评估契约 evidence 文本的全部要求（逐条收口，永不抛错）。"""
    results: List[EvidenceResult] = []
    for req in parse_evidence_requirements(text):
        kind = req["kind"]
        if kind == "file":
            results.append(_evaluate_file(req, cwd))
        elif kind == "cmd":
            results.append(await _evaluate_cmd(req, cwd, timeout_seconds))
        else:
            results.append(
                EvidenceResult(
                    requirement=req["requirement"],
                    kind="manual",
                    passed=True,
                    detail="人工/语义要求（不自动阻断）",
                    advisory=True,
                )
            )
    return results


def hard_failures(results: Optional[List[Any]]) -> List[Dict[str, Any]]:
    """从 evidence_results（dict 列表）筛出硬失败项（advisory 不计）。"""
    failures: List[Dict[str, Any]] = []
    for item in results or []:
        if not isinstance(item, dict):
            continue
        if item.get("passed") or item.get("advisory"):
            continue
        failures.append(item)
    return failures


def failed_evidence_fingerprint(
    results: Optional[List[Any]],
) -> Optional[str]:
    """硬失败项的确定性指纹（复用 gap_fingerprint 通道供重复缺口熔断）。"""
    failures = hard_failures(results)
    if not failures:
        return None
    joined = "|".join(
        sorted(str(item.get("requirement") or "") for item in failures)
    )
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:12]
