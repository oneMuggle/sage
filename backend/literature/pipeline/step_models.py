# ruff: noqa: UP006, UP007, UP035, UP045
"""流水线内核的步骤契约与摘要基元。

纯数据结构 + 哈希与安全读工具，无业务规则，不写盘。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.literature.run_store import read_json, read_jsonl


class StepKind:
    COMMAND = "command"
    LLM_STEP = "llm_step"
    USER_STEP = "user_step"
    TERMINAL = "terminal"

    ALL: Tuple[str, ...] = (COMMAND, LLM_STEP, USER_STEP, TERMINAL)


class TerminalState:
    DONE = "done"
    COMPLETED_DEGRADED = "completed_degraded"
    FAILED = "failed"
    DO_NOT_GENERATE = "do_not_generate"
    LEGACY_UNSUPPORTED = "legacy_unsupported"

    ALL: Tuple[str, ...] = (
        DONE, COMPLETED_DEGRADED, FAILED, DO_NOT_GENERATE, LEGACY_UNSUPPORTED
    )


class RecordCode:
    OK = "ok"
    IDEMPOTENT = "idempotent"
    PUBLISHED_FAILED = "published_failed_validation"
    DEGRADED = "degraded"
    CONTRACT_REJECTED = "contract_rejected"


def canonical_json(data: Any) -> str:
    """键排序 + 紧凑分隔 + UTF-8；跨平台一致的摘要输入。"""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> Optional[str]:
    """读文件算 sha256；文件不存在返回 None。"""
    path = Path(path)
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json_safe(path: Path, default: Any = None) -> Any:
    """读 JSON；文件缺失或语法/编码损坏时返回 default，绝不抛异常。"""
    try:
        return read_json(path, default=default)
    except (ValueError, OSError):
        return default


def read_jsonl_safe(path: Path) -> List[Dict[str, Any]]:
    """读 JSONL。

    文件缺失 → []；读不出/解码失败 → []；**任一行**语法损坏 → []（整个文件视为不可用，
    不做部分解析）；只保留 dict 行，非 dict 行丢弃。
    """
    try:
        rows = read_jsonl(path)
    except (ValueError, OSError):
        return []
    return [row for row in rows if isinstance(row, dict)]


@dataclass(frozen=True)
class Finding:
    code: str
    message: str
    paths: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "paths": list(self.paths),
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> Finding:
        return cls(
            code=str(raw.get("code", "")),
            message=str(raw.get("message", "")),
            paths=tuple(raw.get("paths", []) or []),
        )


@dataclass(frozen=True)
class Step:
    """导航器返回的「恰好一步」。"""

    step_id: str
    kind: str
    stage: str
    title: str
    # LLM_STEP
    prompt_path: Optional[str] = None
    input_paths: Tuple[str, ...] = ()
    output_path: Optional[str] = None
    routing_signal: Optional[str] = None
    # USER_STEP
    question_spec: Optional[Dict[str, Any]] = None
    answer_path: Optional[str] = None
    # COMMAND
    command: Optional[Dict[str, Any]] = None
    # TERMINAL
    terminal_state: Optional[str] = None
    # 通用
    needs_work: Tuple[Finding, ...] = ()
    recovery_budget: int = 0
    recovery_used: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "kind": self.kind,
            "stage": self.stage,
            "title": self.title,
            "prompt_path": self.prompt_path,
            "input_paths": list(self.input_paths),
            "output_path": self.output_path,
            "routing_signal": self.routing_signal,
            "question_spec": self.question_spec,
            "answer_path": self.answer_path,
            "command": self.command,
            "terminal_state": self.terminal_state,
            "needs_work": [f.to_dict() for f in self.needs_work],
            "recovery_budget": self.recovery_budget,
            "recovery_used": self.recovery_used,
        }


@dataclass(frozen=True)
class ProvenanceRequest:
    request_id: str
    stage: str
    prepared_at: str
    inputs: Tuple[Dict[str, str], ...]
    expected_outputs: Tuple[str, ...]
    prompt_path: Optional[str] = None
    prompt_sha256: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "stage": self.stage,
            "prepared_at": self.prepared_at,
            "inputs": [dict(i) for i in self.inputs],
            "expected_outputs": list(self.expected_outputs),
            "prompt_path": self.prompt_path,
            "prompt_sha256": self.prompt_sha256,
        }

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> ProvenanceRequest:
        return cls(
            request_id=str(raw["request_id"]),
            stage=str(raw["stage"]),
            prepared_at=str(raw["prepared_at"]),
            inputs=tuple(
                {"path": str(i["path"]), "sha256": str(i["sha256"])}
                for i in (raw.get("inputs") or [])
            ),
            expected_outputs=tuple(str(x) for x in (raw.get("expected_outputs") or [])),
            prompt_path=raw.get("prompt_path"),
            prompt_sha256=raw.get("prompt_sha256"),
        )


@dataclass(frozen=True)
class RecordOutcome:
    ok: bool
    code: str = RecordCode.OK
    findings: Tuple[Finding, ...] = ()
    published: Tuple[str, ...] = ()
    receipt_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "code": self.code,
            "findings": [f.to_dict() for f in self.findings],
            "published": list(self.published),
            "receipt_path": self.receipt_path,
        }


class PipelineError(Exception):
    """流水线领域错误。code 用于工具层映射到 ToolResult.error 前缀。"""

    def __init__(self, code: str, message: str, findings: Tuple[Finding, ...] = ()):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.findings = findings
