"""写作输入装载：RQ Brief（反查 M1 仓储）+ 文献 Passport（安全边界校验）。

安全边界：``passport_dir`` 必须落在 ``<workspace_path>/.sage/`` 之内，防止
``..`` 穿越读取任意目录（参照 backend/tools/literature_pipeline_tool.py 的
``_resolve_run_dir`` 模式）。所有失败均抛 :class:`InputError` 子类，携带
``status_code``，由路由层统一转成 ``HTTPException``。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.literature.passport import verify_passport
from backend.literature.pipeline_models import paper_record_from_dict
from backend.literature.run_store import read_json, read_jsonl
from backend.research_ideation.models import RQBrief
from backend.research_ideation.store import IdeationSessionRepository


class InputError(Exception):
    """输入装载失败的基类；``status_code`` 由路由层映射为 HTTP 状态码。"""

    status_code = 422


class InvalidInputError(InputError):
    """坏参数：非法 uuid / 路径越界。"""

    status_code = 400


class NotFoundInputError(InputError):
    """引用的资源不存在。"""

    status_code = 404


class ConflictInputError(InputError):
    """资源状态不允许当前操作（如 RQ Brief 未就绪）。"""

    status_code = 409


class UnprocessableInputError(InputError):
    """输入存在但不可用（如 Passport 损坏 / 文献池为空）。"""

    status_code = 422


@dataclass(frozen=True)
class PassportBundle:
    """从材料护照装载的文献侧输入。"""

    passport_dir: str
    papers: Tuple[Any, ...]
    metadata_status: Dict[str, str]
    evidence: Tuple[Dict[str, Any], ...]
    outline_hint: Optional[Dict[str, Any]]
    claims: Tuple[Dict[str, Any], ...] = ()

    @property
    def paper_keys(self) -> Tuple[str, ...]:
        return tuple(paper.paper_key for paper in self.papers)


@dataclass(frozen=True)
class WritingInputs:
    """写作会话的完整输入（RQ Brief + 文献护照）。"""

    brief: RQBrief
    passport: PassportBundle


def _resolved_under(root: Path, raw: str) -> Path:
    """把 ``raw`` 解析为绝对路径，并确认落在 ``root`` 之内。"""
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise InvalidInputError(
            f"passport_dir 越界（必须位于 {root} 之内）: {raw}"
        ) from exc
    return resolved


def _format_passport_failure(verdict: Dict[str, Any]) -> str:
    reason = str(verdict.get("reason") or "").strip()
    missing = verdict.get("missing") or []
    mismatched = verdict.get("mismatched") or []
    parts: List[str] = ["材料护照校验失败"]
    if reason:
        parts.append(reason)
    if missing:
        parts.append("缺失文件: " + ", ".join(str(item) for item in missing))
    if mismatched:
        parts.append("哈希不匹配: " + ", ".join(str(item) for item in mismatched))
    return "；".join(parts)


def load_passport(passport_dir: str, workspace_path: str) -> PassportBundle:
    """校验并装载 ``passport_dir`` 内的文献输入。"""
    if not passport_dir or not passport_dir.strip():
        raise InvalidInputError("passport_dir 不能为空")
    if not workspace_path or not workspace_path.strip():
        raise InvalidInputError("workspace_path 不能为空")

    sage_root = Path(workspace_path).expanduser().resolve() / ".sage"
    resolved = _resolved_under(sage_root, passport_dir.strip())
    if not resolved.is_dir():
        raise UnprocessableInputError(f"passport 目录不存在: {resolved}")

    verdict = verify_passport(resolved)
    if not verdict.get("ok"):
        raise UnprocessableInputError(_format_passport_failure(verdict))

    papers_path = resolved / "papers.jsonl"
    if not papers_path.is_file():
        raise UnprocessableInputError("passport 缺少 papers.jsonl")
    papers: List[Any] = []
    for raw in read_jsonl(papers_path):
        try:
            papers.append(paper_record_from_dict(raw))
        except ValueError as exc:
            raise UnprocessableInputError(f"papers.jsonl 条目非法: {exc}") from exc
    if not papers:
        raise UnprocessableInputError("papers.jsonl 为空：文献池为空，无法开始写作")

    metadata_status: Dict[str, str] = {}
    metadata_raw = read_json(resolved / "metadata_verification.json", default=None)
    if isinstance(metadata_raw, dict):
        for item in metadata_raw.get("items") or []:
            if not isinstance(item, dict):
                continue
            key = item.get("paper_key")
            if key:
                metadata_status[str(key)] = str(item.get("status") or "unverified")

    evidence: List[Dict[str, Any]] = []
    evidence_path = resolved / "evidence.jsonl"
    if evidence_path.is_file():
        evidence = [row for row in read_jsonl(evidence_path) if isinstance(row, dict)]

    outline_raw = read_json(resolved / "outline.json", default=None)
    outline_hint = outline_raw if isinstance(outline_raw, dict) else None

    claims: List[Dict[str, Any]] = []
    claims_path = resolved / "claims.jsonl"
    if claims_path.is_file():
        claims = [row for row in read_jsonl(claims_path) if isinstance(row, dict)]

    return PassportBundle(
        passport_dir=str(resolved),
        papers=tuple(papers),
        metadata_status=metadata_status,
        evidence=tuple(evidence),
        outline_hint=outline_hint,
        claims=tuple(claims),
    )


def load_rq_brief(
    ideation_session_id: str,
    repository: IdeationSessionRepository,
) -> RQBrief:
    """反查 M1 选题会话取 RQ Brief（不信任客户端内联 brief）。"""
    if not ideation_session_id or not ideation_session_id.strip():
        raise InvalidInputError("ideation_session_id 不能为空")
    try:
        session_uuid = uuid.UUID(ideation_session_id.strip())
    except (ValueError, AttributeError, TypeError) as exc:
        raise InvalidInputError(
            f"无效的 ideation_session_id: {ideation_session_id!r}"
        ) from exc

    session = repository.get(session_uuid)
    if session is None:
        raise NotFoundInputError(f"选题会话不存在: {ideation_session_id}")
    if session.brief is None:
        raise ConflictInputError("选题会话尚未 finalize，无法取得 RQ Brief")
    return session.brief


def load_writing_inputs(
    ideation_session_id: str,
    passport_dir: str,
    workspace_path: str,
    repository: IdeationSessionRepository,
) -> WritingInputs:
    """组合装载 RQ Brief + Passport（两者均必需）。"""
    brief = load_rq_brief(ideation_session_id, repository)
    passport = load_passport(passport_dir, workspace_path)
    return WritingInputs(brief=brief, passport=passport)
