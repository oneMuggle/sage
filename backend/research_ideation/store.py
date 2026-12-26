"""选题构思会话的 SQLite 仓储（沿用 research_project/store.py 的加锁事务模式）。"""

from __future__ import annotations

import json
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
<<<<<<< HEAD
from typing import Optional, Tuple
=======
from typing import Optional
>>>>>>> origin/main

from backend.data.database import _SQLITE_LOCK, Database
from backend.research_ideation.models import (
    FalsificationPrediction,
    IdeaQuality,
    IdeaQualityAxis,
    IdeationSession,
    IdeationTurn,
    MethodLineageNode,
    NaiveBaseline,
    RQBrief,
    SeedLiterature,
    UserDirectionDisposition,
    UserIntent,
)


class IdeationSessionRepository:
    def __init__(self, db: Database):
        self.db = db

    def ensure_schema(self) -> None:
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            caller_owns_transaction = conn.in_transaction
            conn.execute("""
                CREATE TABLE IF NOT EXISTS ideation_sessions (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT,
                    status TEXT NOT NULL,
                    initial_direction TEXT NOT NULL,
                    turns_json TEXT NOT NULL DEFAULT '[]',
                    brief_json TEXT,
                    max_turns INTEGER NOT NULL DEFAULT 10,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            if not caller_owns_transaction:
                conn.commit()

    @contextmanager
    def _transaction(self):
        with _SQLITE_LOCK:
            conn = self.db.get_connection()
            if conn.in_transaction:
                raise RuntimeError(
                    "ideation repository requires an idle database connection"
                )
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def create(self, session: IdeationSession) -> None:
        turns_json = self._serialize_turns(session.turns)
        with self._transaction() as conn:
            conn.execute(
                """INSERT INTO ideation_sessions
                   (id, workspace_id, status, initial_direction,
                    turns_json, brief_json, max_turns, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(session.id),
                    session.workspace_id,
                    session.status.value,
                    session.initial_direction,
                    turns_json,
                    None,
                    session.max_turns,
                    session.created_at.isoformat(),
                    session.updated_at.isoformat(),
                ),
            )

    def get(self, session_id: uuid.UUID) -> Optional[IdeationSession]:
        conn = self.db.get_connection()
        row = conn.execute(
            "SELECT * FROM ideation_sessions WHERE id = ?", (str(session_id),)
        ).fetchone()
        if row is None:
            return None
        return self._row_to_session(row)

    def update(self, session: IdeationSession) -> None:
        turns_json = self._serialize_turns(session.turns)
        brief_json = self._serialize_brief(session.brief) if session.brief else None
        with self._transaction() as conn:
            cursor = conn.execute(
                """UPDATE ideation_sessions
                   SET status = ?, turns_json = ?, brief_json = ?, updated_at = ?
                   WHERE id = ?""",
                (
                    session.status.value,
                    turns_json,
                    brief_json,
                    datetime.now(timezone.utc).isoformat(),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
                    str(session.id),
                ),
            )
            if cursor.rowcount == 0:
                raise ValueError(f"Ideation session {session.id} not found")

    @staticmethod
<<<<<<< HEAD
    def _serialize_turns(turns: Tuple[IdeationTurn, ...]) -> str:
=======
    def _serialize_turns(turns: tuple[IdeationTurn, ...]) -> str:
>>>>>>> origin/main
        return json.dumps(
            [
                {
                    "role": t.role,
                    "content": t.content,
                    "turn_number": t.turn_number,
                    "detected_intent": t.detected_intent,
                }
                for t in turns
            ]
        )

    @staticmethod
    def _serialize_brief(brief: Optional[RQBrief]) -> Optional[str]:
        if brief is None:
            return None
        return json.dumps(
            {
                "research_question": brief.research_question,
                "hypotheses": list(brief.hypotheses),
                "key_concepts": list(brief.key_concepts),
                "method_hints": list(brief.method_hints),
                "seed_literature": [
                    {
                        "title": s.title,
                        "authors": list(s.authors),
                        "year": s.year,
                        "url": s.url,
                        "relevance_note": s.relevance_note,
                        # P2-1 核验标记（此前遗漏，回读会丢）
                        "is_verified": s.is_verified,
                        "verified_paper_key": s.verified_paper_key,
                        "verified_url": s.verified_url,
                    }
                    for s in brief.seed_literature
                ],
                "user_intent": brief.user_intent,
                # P2-3：可证伪性与选题质量
                "falsification_predictions": [
                    {
                        "minimal_experiment": p.minimal_experiment,
                        "metric": p.metric,
                        "expected_direction": p.expected_direction,
                        "load_bearing_variable": p.load_bearing_variable,
                        "negative_control": p.negative_control,
                        "executed": p.executed,
                        "observed_direction": p.observed_direction,
                        "observed_note": p.observed_note,
                    }
                    for p in brief.falsification_predictions
                ],
                "naive_baseline": (
                    {
                        "naive_approach": brief.naive_baseline.naive_approach,
                        "why_insufficient": brief.naive_baseline.why_insufficient,
                    }
                    if brief.naive_baseline
                    else None
                ),
                "idea_quality": (
                    {
                        "axes": [
                            {
                                "axis": a.axis,
                                "score": a.score,
                                "evidence": list(a.evidence),
                                "rationale": a.rationale,
                            }
                            for a in brief.idea_quality.axes
                        ],
                        "pairwise_wins": brief.idea_quality.pairwise_wins,
                        "pairwise_losses": brief.idea_quality.pairwise_losses,
                    }
                    if brief.idea_quality
                    else None
                ),
                # M2 P1-4：IdeaSpark 式契约
                "bottleneck_statement": brief.bottleneck_statement,
                "method_lineage": [
                    {
                        "name": node.name,
                        "age_years": node.age_years,
                        "provenance": node.provenance,
                    }
                    for node in brief.method_lineage
                ],
                "user_direction": brief.user_direction,
                "excluded_direction": brief.excluded_direction,
                "user_direction_disposition": (
                    {
                        "verdict": brief.user_direction_disposition.verdict,
                        "reason": brief.user_direction_disposition.reason,
                    }
                    if brief.user_direction_disposition
                    else None
                ),
            }
        )

    @staticmethod
    def _row_to_session(row) -> IdeationSession:
        turns_data = json.loads(row["turns_json"])
        turns = tuple(
            IdeationTurn(
                role=t["role"],
                content=t["content"],
                turn_number=t["turn_number"],
                detected_intent=t.get("detected_intent"),
            )
            for t in turns_data
        )
        brief_data = json.loads(row["brief_json"]) if row["brief_json"] else None
        brief = _brief_from_dict(brief_data) if brief_data else None
        return IdeationSession(
            id=uuid.UUID(row["id"]),
            workspace_id=row["workspace_id"],
            status=UserIntent(row["status"]),
            initial_direction=row["initial_direction"],
            turns=turns,
            brief=brief,
            max_turns=row["max_turns"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )


def _brief_from_dict(data: dict) -> RQBrief:
    seeds = tuple(
        SeedLiterature(
            title=s["title"],
            authors=tuple(s.get("authors", ())),
            year=s.get("year"),
            url=s.get("url"),
            relevance_note=s.get("relevance_note", ""),
            is_verified=bool(s.get("is_verified", False)),
            verified_paper_key=s.get("verified_paper_key"),
            verified_url=s.get("verified_url"),
        )
        for s in data.get("seed_literature", ())
    )
    return RQBrief(
        research_question=data["research_question"],
        hypotheses=tuple(data.get("hypotheses", ())),
        key_concepts=tuple(data.get("key_concepts", ())),
        method_hints=tuple(data.get("method_hints", ())),
        seed_literature=seeds,
        user_intent=data.get("user_intent", "exploratory"),
        falsification_predictions=_predictions_from_dict(data.get("falsification_predictions")),
        naive_baseline=_naive_baseline_from_dict(data.get("naive_baseline")),
        idea_quality=_idea_quality_from_dict(data.get("idea_quality")),
        bottleneck_statement=str(data.get("bottleneck_statement") or ""),
        method_lineage=_method_lineage_from_dict(data.get("method_lineage")),
        user_direction=str(data.get("user_direction") or ""),
        excluded_direction=str(data.get("excluded_direction") or ""),
        user_direction_disposition=_direction_disposition_from_dict(
            data.get("user_direction_disposition")
        ),
    )


def _method_lineage_from_dict(raw: object) -> tuple:
    """从 JSON 还原方法谱系节点（容错：非列表/非字典元素跳过）。"""
    if not isinstance(raw, list):
        return ()
    nodes = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        age_raw = item.get("age_years")
        try:
            age = (
                int(age_raw)
                if age_raw is not None and str(age_raw).strip() != ""
                else None
            )
        except (TypeError, ValueError):
            age = None
        nodes.append(
            MethodLineageNode(
                name=name,
                age_years=age,
                provenance=str(item.get("provenance") or ""),
            )
        )
    return tuple(nodes)


def _direction_disposition_from_dict(
    raw: object,
) -> Optional[UserDirectionDisposition]:
    """从 JSON 还原用户方向处置（非法/缺 verdict → None）。"""
    if not isinstance(raw, dict):
        return None
    verdict = str(raw.get("verdict") or "").strip().lower()
    if not verdict:
        return None
    return UserDirectionDisposition(
        verdict=verdict, reason=str(raw.get("reason") or "")
    )


<<<<<<< HEAD
def _predictions_from_dict(raw: object) -> Tuple[FalsificationPrediction, ...]:
=======
def _predictions_from_dict(raw: object) -> tuple[FalsificationPrediction, ...]:
>>>>>>> origin/main
    """从 JSON 还原可证伪性预测列表（容错：非列表/非字典元素跳过）。"""
    if not isinstance(raw, list):
        return ()
    predictions = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        predictions.append(
            FalsificationPrediction(
                minimal_experiment=str(item.get("minimal_experiment", "")),
                metric=str(item.get("metric", "")),
                expected_direction=str(item.get("expected_direction", "")),
                load_bearing_variable=str(item.get("load_bearing_variable", "")),
                negative_control=str(item.get("negative_control", "")),
                executed=bool(item.get("executed", False)),
                observed_direction=str(item.get("observed_direction", "")),
                observed_note=str(item.get("observed_note", "")),
            )
        )
    return tuple(predictions)


def _naive_baseline_from_dict(raw: object) -> Optional[NaiveBaseline]:
    """从 JSON 还原 naive baseline（非字典 → None）。"""
    if not isinstance(raw, dict):
        return None
    return NaiveBaseline(
        naive_approach=str(raw.get("naive_approach", "")),
        why_insufficient=str(raw.get("why_insufficient", "")),
    )


def _idea_quality_from_dict(raw: object) -> Optional[IdeaQuality]:
    """从 JSON 还原三轴评分（非字典 → None）。"""
    if not isinstance(raw, dict):
        return None
    raw_axes = raw.get("axes")
    axes = []
    if isinstance(raw_axes, list):
        for item in raw_axes:
            if not isinstance(item, dict):
                continue
            evidence = item.get("evidence")
            axes.append(
                IdeaQualityAxis(
                    axis=str(item.get("axis", "")),
                    score=int(item.get("score", 0) or 0),
                    evidence=tuple(str(e) for e in evidence) if isinstance(evidence, list) else (),
                    rationale=str(item.get("rationale", "")),
                )
            )
    return IdeaQuality(
        axes=tuple(axes),
        pairwise_wins=int(raw.get("pairwise_wins", 0) or 0),
        pairwise_losses=int(raw.get("pairwise_losses", 0) or 0),
    )
