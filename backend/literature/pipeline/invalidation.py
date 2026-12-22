# ruff: noqa: UP006, UP007, UP035, UP045
"""失效传播：已记录阶段的 receipt 输入/输出哈希 vs 当前文件。

对标 ResearchStudio quality contract 的「输入哈希绑定 → 核心改动使相关
检查失效」：上游阶段重跑导致输入文件变化后，下游阶段已落盘的 receipt
不再可信 —— ``detect_stale_stages`` 找出这些阶段，导航器对 stale 阶段
不再跳过（返回该阶段步骤并附 ``stale_inputs`` finding），实现「重新
跑上游 → 下游自动回退到未满足」。

只读：不写任何文件。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .phases import phases_for
from .step_models import read_json_safe, sha256_file

STALE_CODE = "stale_inputs"
MODIFIED_OUTPUT_CODE = "modified_output"
MISSING_FILE_CODE = "missing_file"
REQUEST_SUPERSEDED_CODE = "request_superseded"


@dataclass(frozen=True)
class StaleStage:
    """一个已记录但产物/输入与 receipt 不再一致的阶段。"""

    stage: str
    kind: str
    paths: Tuple[str, ...]

    @property
    def message(self) -> str:
        if self.kind == STALE_CODE:
            joined = ", ".join(self.paths)
            return f"阶段输入已变更，需重跑: {joined}"
        if self.kind == MODIFIED_OUTPUT_CODE:
            joined = ", ".join(self.paths)
            return f"已发布产物被外部修改: {joined}"
        if self.kind == REQUEST_SUPERSEDED_CODE:
            joined = ", ".join(self.paths)
            return f"request 已更新（输入变更）但 receipt 未重录: {joined}"
        joined = ", ".join(self.paths)
        return f"记录在案的输入/输出文件缺失: {joined}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "kind": self.kind,
            "paths": list(self.paths),
            "message": self.message,
        }


def _pairs(items: Any) -> List[Tuple[str, str]]:
    """[{path, sha256}] → [(path, sha256)]；非法条目跳过。"""
    out: List[Tuple[str, str]] = []
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        sha = item.get("sha256")
        if isinstance(path, str) and isinstance(sha, str) and path and sha:
            out.append((path, sha))
    return out


def _recorded_digest(
    run_dir: Path, stage: str,
) -> Optional[Tuple[List[Tuple[str, str]], List[Tuple[str, str]], bool]]:
    """读阶段的 (inputs, outputs, superseded) 记录；未记录/不完整 → None。

    - 命令阶段 receipt：``{command: true, inputs: [...], outputs: [...]}``；
    - LLM 阶段 receipt：``{request_id, published: [...], validators: {...}}``，
      inputs 取自 ``request.json`` 的 ``inputs``。``request.json`` 是可变文件
      （输入变更时 prepare 会重写并换新 request_id）——因此先核对
      ``receipt.request_id == request.request_id``：不一致即该阶段「已重
      prepare 但未重录」，判 ``superseded``（否则单次失败的 prepare 就能把
      stale 标记洗白）；``validators`` 非 dict 视为「写了一半」的 receipt
      （见 transactions R7-3 两段写）→ None，不据此判 stale。
    """
    prov = Path(run_dir) / "provenance" / stage
    receipt = read_json_safe(prov / "receipt.json")
    if not isinstance(receipt, dict):
        return None
    if receipt.get("command") is True:
        return (
            _pairs(receipt.get("inputs")),
            _pairs(receipt.get("outputs")),
            False,
        )
    if not isinstance(receipt.get("validators"), dict):
        return None
    request = read_json_safe(prov / "request.json")
    if not isinstance(request, dict):
        return None
    inputs = _pairs(request.get("inputs"))
    superseded = str(receipt.get("request_id") or "") != str(
        request.get("request_id") or ""
    )
    return inputs, _pairs(receipt.get("published")), superseded


def detect_stale_stages(run_dir: Path) -> Tuple[StaleStage, ...]:
    """按阶段顺序返回 stale 阶段列表（只读）。"""
    rd = Path(run_dir)
    stale: List[StaleStage] = []
    for phase in phases_for(rd):
        digest = _recorded_digest(rd, phase.stage)
        if digest is None:
            continue
        inputs, outputs, superseded = digest
        if not inputs and not outputs and not superseded:
            continue
        if superseded:
            stale.append(
                StaleStage(
                    phase.stage,
                    REQUEST_SUPERSEDED_CODE,
                    tuple(dict.fromkeys(path for path, _ in inputs)),
                )
            )
            continue
        missing: List[str] = []
        changed_inputs: List[str] = []
        changed_outputs: List[str] = []
        for path, expected in inputs:
            current = sha256_file(rd / path)
            if current is None:
                missing.append(path)
            elif current != expected:
                changed_inputs.append(path)
        for path, expected in outputs:
            current = sha256_file(rd / path)
            if current is None:
                missing.append(path)
            elif current != expected:
                changed_outputs.append(path)
        if missing:
            stale.append(
                StaleStage(
                    phase.stage, MISSING_FILE_CODE,
                    tuple(dict.fromkeys(missing)),
                )
            )
        elif changed_inputs:
            stale.append(
                StaleStage(
                    phase.stage, STALE_CODE,
                    tuple(dict.fromkeys(changed_inputs)),
                )
            )
        elif changed_outputs:
            stale.append(
                StaleStage(
                    phase.stage, MODIFIED_OUTPUT_CODE,
                    tuple(dict.fromkeys(changed_outputs)),
                )
            )
    return tuple(stale)


__all__ = [
    "MISSING_FILE_CODE",
    "MODIFIED_OUTPUT_CODE",
    "REQUEST_SUPERSEDED_CODE",
    "STALE_CODE",
    "StaleStage",
    "detect_stale_stages",
]
