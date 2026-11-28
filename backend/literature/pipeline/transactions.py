# ruff: noqa: UP006, UP007, UP035, UP045
"""事务三元组：prepare / record / receipt。

本 task 实现 prepare 与 read_request；record 在 Task 7 实现。
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from backend.literature.run_store import read_json, write_json

from .phases import find_phase
from .prompts import PROMPTS
from .step_models import (
    PipelineError,
    ProvenanceRequest,
    sha256_file,
    sha256_text,
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017 — py38 兼容


def _make_request_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")  # noqa: UP017 — py38 兼容
    suffix = secrets.token_hex(3)
    return f"lit-{ts}-{suffix}"


def _snapshot_inputs(run_dir: Path, paths) -> tuple:
    """为每个输入路径算 sha256；缺失即抛错。"""
    result = []
    for rel in paths:
        full = Path(run_dir) / rel
        h = sha256_file(full)
        if h is None:
            raise PipelineError("missing_input", f"输入文件缺失: {rel}")
        result.append({"path": rel, "sha256": h})
    return tuple(result)


def _render_prompt(phase, run_dir: Path) -> Optional[str]:
    """根据 phase.prompt_file 渲染提示词模板。"""
    if not phase.prompt_file:
        return None
    template = PROMPTS.get(phase.prompt_file)
    if template is None:
        return None
    meta = read_json(Path(run_dir) / "meta.json", default={}) or {}
    topic = str(meta.get("topic", ""))
    scope_data = read_json(Path(run_dir) / "scope.json", default={}) or {}
    scope = str(scope_data.get("answer", ""))
    return template.format(
        topic=topic, scope=scope, stage=phase.stage,
        section_id=(
            phase.stage.replace("draft_section_", "") if phase.is_dynamic else ""
        ),
        section_title=(
            phase.title.replace("撰写分节草稿：", "")
            if phase.is_dynamic else ""
        ),
    )


def read_request(run_dir: Path, stage: str) -> Optional[ProvenanceRequest]:
    """读 provenance/<stage>/request.json；不存在返回 None。"""
    raw = read_json(Path(run_dir) / "provenance" / stage / "request.json")
    if not isinstance(raw, dict):
        return None
    try:
        return ProvenanceRequest.from_dict(raw)
    except (KeyError, TypeError, ValueError):
        return None


def prepare(run_dir: Path, stage: str) -> ProvenanceRequest:
    """为阶段 prepare 请求：写 prompt.md + request.json。

    幂等：若已存在 request 且输入 sha256 全匹配，直接返回旧 request。
    输入变更 → 新 request_id。
    """
    rd = Path(run_dir)
    phase = find_phase(rd, stage)

    inputs = _snapshot_inputs(rd, phase.inputs)

    existing = read_request(rd, stage)
    if existing is not None:
        existing_inputs = {i["path"]: i["sha256"] for i in existing.inputs}
        current_inputs = {i["path"]: i["sha256"] for i in inputs}
        if (existing_inputs == current_inputs
                and set(existing.expected_outputs) == set(phase.outputs)):
            return existing

    prov_dir = rd / "provenance" / stage
    prov_dir.mkdir(parents=True, exist_ok=True)
    prompt_text = _render_prompt(phase, rd)
    prompt_path = None
    prompt_sha = None
    if prompt_text is not None:
        prompt_path = f"provenance/{stage}/prompt.md"
        (prov_dir / "prompt.md").write_text(prompt_text, encoding="utf-8")
        prompt_sha = sha256_text(prompt_text)

    request = ProvenanceRequest(
        request_id=_make_request_id(),
        stage=stage,
        prepared_at=_now_iso(),
        inputs=inputs,
        expected_outputs=phase.outputs,
        prompt_path=prompt_path,
        prompt_sha256=prompt_sha,
    )
    write_json(prov_dir / "request.json", request.to_dict())
    return request
