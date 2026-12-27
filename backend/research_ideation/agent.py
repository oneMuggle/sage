"""ResearchIdeationAgent：苏格拉底式选题对话核心。

组合 LLMClient（不继承 SageAgent —— Socratic 对话是 user-in-the-loop，
与 SageAgent 的 autonomous ReAct 循环本质不同）。
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import List, Optional, Tuple

from backend.core.legacy.llm_client import LLMClient
from backend.research_ideation.intent_detector import detect_intent
from backend.research_ideation.literature_verify import (
    collect_workspace_papers,
    verify_seeds,
)
from backend.research_ideation.models import (
    DEFAULT_MAX_TURNS,
    MAX_MAX_TURNS,
    MIN_MAX_TURNS,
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
from backend.research_ideation.store import IdeationSessionRepository

log = logging.getLogger(__name__)

_INTENT_DETECT_INTERVAL = 3

_SYSTEM_PROMPT = (
    "你是一位资深的学术研究导师，风格是苏格拉底式对话：\n"
    "- 通过提问引导用户思考，而不是直接给出答案\n"
    "- 帮助用户从模糊的兴趣收敛到具体、可检验的研究问题\n"
    "- 每次回复不超过 200 字，末尾以一个引导性问题结束\n"
    "- 用中文对话，学术语境\n"
    "- 你还有 {remaining} 轮对话机会，请合理规划节奏\n"
)

_FINALIZE_PROMPT = (
    "根据以上对话，生成一份结构化的 RQ Brief（Research Question Brief）。\n"
    "只输出一个 JSON 对象，不要输出其他内容。格式：\n"
    "{\n"
    '  "research_question": "一句话描述研究问题",\n'
    '  "hypotheses": ["假设1", "假设2"],\n'
    '  "key_concepts": ["概念1", "概念2"],\n'
    '  "method_hints": ["方法建议1"],\n'
    '  "seed_literature": [\n'
    '    {"title": "建议检索的文献主题", "authors": [], "year": null, "url": null, "relevance_note": "为何选入"}\n'
    "  ],\n"
    '  "falsification_predictions": [\n'
    '    {"minimal_experiment": "能推翻结论的最小实验", "metric": "观测指标",'
    ' "expected_direction": "increase|decrease|no_change", "load_bearing_variable": "具体的承重变量名",'
    ' "negative_control": "负控（不能是去掉承重变量本身）", "executed": false,'
    ' "observed_direction": "", "observed_note": ""}\n'
    "  ],\n"
    '  "naive_baseline": {"naive_approach": "最朴素的实现", "why_insufficient": "为什么它已经不行"},\n'
    '  "idea_quality": {\n'
    '    "axes": [\n'
    '      {"axis": "A", "score": 4, "evidence": ["原文逐字片段"], "rationale": "评分理由"},\n'
    '      {"axis": "B", "score": 4, "evidence": ["原文逐字片段"], "rationale": "评分理由"},\n'
    '      {"axis": "C", "score": 4, "evidence": ["原文逐字片段"], "rationale": "评分理由"}\n'
    "    ],\n"
    '    "pairwise_wins": 0, "pairwise_losses": 0\n'
    "  },\n"
    '  "user_intent": "exploratory 或 goal_oriented",\n'
    '  "bottleneck_statement": "领域瓶颈：只写失败机制不写解法，句中带至少 2 处 [cite:paper_key]",\n'
    '  "method_lineage": [\n'
    '    {"name": "方法或思路名", "age_years": 20, "provenance": "retrieved 或 parametric"}\n'
    "  ],\n"
    '  "user_direction": "用户明示的方向（会话原文逐字摘录；没有则空字符串）",\n'
    '  "excluded_direction": "用户排除的方向（会话原文逐字摘录；没有则空字符串）",\n'
    '  "user_direction_disposition": {"verdict": "adopted 或 departed 或 n_a", "reason": "偏离时必须写理由"}\n'
    "}\n"
    "另外必须给出以下三块内容，否则选题不可证伪，会被判为提示问题：\n"
    "- falsification_predictions：至少一条，说明怎样才算被推翻（最小实验 + 指标 + 预期方向 + 承重变量 + 负控）\n"
    "- naive_baseline：最朴素的版本是什么，以及它为什么已经不行\n"
    "- idea_quality：A/B/C 三轴评分，每轴必须引用对话原文的**逐字片段**作为证据\n"
    "- bottleneck_statement：领域瓶颈陈述（失败机制，不写解法；引用至少 2 篇文献 [cite:key]）\n"
    "- method_lineage：候选思路的方法谱系祖先（name + age_years + provenance），用于检测旧法重提\n"
    "- user_direction / excluded_direction：从对话原文**逐字摘录**；并给出 adopted/departed/n_a 处置（departed 必须写理由）\n"
)


class ResearchIdeationAgent:
    def __init__(
        self,
        llm_client: LLMClient,
        repository: IdeationSessionRepository,
    ):
        self.llm_client = llm_client
        self.repository = repository

    async def start(
        self,
        initial_direction: str,
        workspace_id: Optional[str] = None,
        max_turns: Optional[int] = None,
    ) -> IdeationSession:
        """开始一次新的选题对话，返回包含首轮 agent 响应的 session。"""
        resolved_max_turns = DEFAULT_MAX_TURNS if max_turns is None else max_turns
        if resolved_max_turns < MIN_MAX_TURNS or resolved_max_turns > MAX_MAX_TURNS:
            raise ValueError(
                f"max_turns 必须在 {MIN_MAX_TURNS}–{MAX_MAX_TURNS} 之间"
            )
        session_id = uuid.uuid4()
        session = IdeationSession(
            id=session_id,
            workspace_id=workspace_id,
            status=UserIntent.EXPLORING,
            initial_direction=initial_direction,
            turns=(),
            brief=None,
            max_turns=resolved_max_turns,
        )

        agent_response = await self._call_llm(session)
        first_turn = IdeationTurn(
            role="agent",
            content=agent_response,
            turn_number=1,
        )
        session = replace(
            session,
            turns=(first_turn,),
            updated_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        self.repository.create(session)
        return session

    async def turn(
        self,
        session_id: uuid.UUID,
        user_message: str,
    ) -> IdeationSession:
        """追加一轮用户输入并生成 agent 响应。"""
        session = self.repository.get(session_id)
        if session is None:
            raise ValueError(f"Ideation session {session_id} not found")
        if session.status == UserIntent.BRIEF_READY:
            raise RuntimeError("Cannot add turns to a finalized session")
        if len(session.turns) >= session.max_turns:
            raise RuntimeError(
                f"Maximum turns ({session.max_turns}) reached; "
                "extend the session or call finalize()"
            )

        user_turn = IdeationTurn(
            role="user",
            content=user_message,
            turn_number=len(session.turns) + 1,
        )
        turns_with_user = session.turns + (user_turn,)

        new_status = session.status
        if len(turns_with_user) % _INTENT_DETECT_INTERVAL == 0:
            new_status = await detect_intent(
                self.llm_client,
                list(turns_with_user),
                session.status,
            )

        agent_response = await self._call_llm(
            session, extra_turns=(user_turn,)
        )
        agent_turn = IdeationTurn(
            role="agent",
            content=agent_response,
            turn_number=len(turns_with_user) + 1,
            detected_intent=new_status.value
            if new_status != session.status
            else None,
        )

        session = replace(
            session,
            turns=turns_with_user + (agent_turn,),
            status=new_status,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        self.repository.update(session)
        return session

    async def extend(
        self,
        session_id: uuid.UUID,
        additional_turns: int,
    ) -> IdeationSession:
        """延展会话轮次上限（上限协商：达顶后用户选择继续）。"""
        session = self.repository.get(session_id)
        if session is None:
            raise ValueError(f"Ideation session {session_id} not found")
        if session.status == UserIntent.BRIEF_READY:
            raise RuntimeError("Cannot extend a finalized session")
        if additional_turns < 1:
            # 入参范围由 HTTP DTO 校验（422）；此处仅作防御，按业务约束处理
            raise RuntimeError("additional_turns 必须 ≥ 1")
        new_max = session.max_turns + additional_turns
        if new_max > MAX_MAX_TURNS:
            raise RuntimeError(
                f"max_turns would exceed ceiling {MAX_MAX_TURNS} "
                f"(current {session.max_turns})"
            )
        extended = replace(
            session,
            max_turns=new_max,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        self.repository.update(extended)
        return extended

    async def finalize(self, session_id: uuid.UUID) -> IdeationSession:
        """基于当前对话生成 RQ Brief，状态转为 brief_ready。"""
        session = self.repository.get(session_id)
        if session is None:
            raise ValueError(f"Ideation session {session_id} not found")
        if session.status == UserIntent.BRIEF_READY:
            return session

        brief = await self._generate_brief(session)
        # P2-1：对照 workspace 内真实文献池核验种子文献（确定性，只读）。
        if session.workspace_id:
            papers = collect_workspace_papers(session.workspace_id)
            if papers:
                brief = replace(
                    brief,
                    seed_literature=verify_seeds(brief.seed_literature, papers),
                )
        session = replace(
            session,
            brief=brief,
            status=UserIntent.BRIEF_READY,
            updated_at=datetime.now(timezone.utc),  # noqa: UP017 — datetime.UTC 仅 Py3.11+
        )
        self.repository.update(session)
        return session

    async def _call_llm(
        self,
        session: IdeationSession,
        extra_turns: Tuple[IdeationTurn, ...] = (),
    ) -> str:
        remaining = session.max_turns - len(session.turns) - len(extra_turns)
        messages: List[dict] = [
            {
                "role": "system",
                "content": _SYSTEM_PROMPT.format(remaining=max(remaining, 1)),
            }
        ]
        for t in session.turns + extra_turns:
            role = "user" if t.role == "user" else "assistant"
            messages.append({"role": role, "content": t.content})
        response = await self.llm_client.chat(messages=messages)
        return response.content

    async def _generate_brief(self, session: IdeationSession) -> RQBrief:
        messages: List[dict] = [
            {
                "role": "system",
                "content": _FINALIZE_PROMPT,
            }
        ]
        if (session.initial_direction or "").strip():
            messages.append(
                {
                    "role": "user",
                    "content": f"用户初始方向：{session.initial_direction}",
                }
            )
        for t in session.turns:
            role = "user" if t.role == "user" else "assistant"
            messages.append({"role": role, "content": t.content})
        response = await self.llm_client.chat(messages=messages)

        try:
            data = json.loads(response.content.strip())
        except json.JSONDecodeError as exc:
            log.error("finalize LLM response not valid JSON: %r", response.content)
            raise RuntimeError("LLM failed to produce a valid RQ Brief") from exc

        seeds = tuple(
            SeedLiterature(
                title=s.get("title", ""),
                authors=tuple(s.get("authors", ())),
                year=s.get("year"),
                url=s.get("url"),
                relevance_note=s.get("relevance_note", ""),
            )
            for s in data.get("seed_literature", ())
        )
        return RQBrief(
            research_question=data.get("research_question", ""),
            hypotheses=tuple(data.get("hypotheses", ())),
            key_concepts=tuple(data.get("key_concepts", ())),
            method_hints=tuple(data.get("method_hints", ())),
            seed_literature=seeds,
            user_intent=data.get("user_intent", "exploratory"),
            falsification_predictions=_parse_predictions(data.get("falsification_predictions")),
            naive_baseline=_parse_naive_baseline(data.get("naive_baseline")),
            idea_quality=_parse_idea_quality(data.get("idea_quality")),
            bottleneck_statement=str(data.get("bottleneck_statement") or ""),
            method_lineage=_parse_method_lineage(data.get("method_lineage")),
            user_direction=str(data.get("user_direction") or ""),
            excluded_direction=str(data.get("excluded_direction") or ""),
            user_direction_disposition=_parse_direction_disposition(
                data.get("user_direction_disposition")
            ),
        )


def _as_bool(value: object) -> bool:
    """LLM 可能把布尔写成字符串（"false"），需按语义还原。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "是")
    return bool(value)


def _as_int(value: object, default: int = 0) -> int:
    """LLM 可能写出非数字分数，容错回落。"""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _parse_predictions(raw: object) -> Tuple[FalsificationPrediction, ...]:
    """解析可证伪性预测列表（容错：非列表/非字典元素跳过）。"""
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
                executed=_as_bool(item.get("executed", False)),
                observed_direction=str(item.get("observed_direction", "")),
                observed_note=str(item.get("observed_note", "")),
            )
        )
    return tuple(predictions)


def _parse_naive_baseline(raw: object) -> Optional[NaiveBaseline]:
    """解析 naive baseline（缺字段留空，由门禁如实报问题）。"""
    if not isinstance(raw, dict):
        return None
    return NaiveBaseline(
        naive_approach=str(raw.get("naive_approach", "")),
        why_insufficient=str(raw.get("why_insufficient", "")),
    )


def _parse_idea_quality(raw: object) -> Optional[IdeaQuality]:
    """解析三轴评分（容错：非列表/非字典元素跳过）。"""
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
                    score=_as_int(item.get("score")),
                    evidence=tuple(str(item) for item in evidence) if isinstance(evidence, list) else (),
                    rationale=str(item.get("rationale", "")),
                )
            )
    return IdeaQuality(
        axes=tuple(axes),
        pairwise_wins=_as_int(raw.get("pairwise_wins")),
        pairwise_losses=_as_int(raw.get("pairwise_losses")),
    )


def _parse_method_lineage(raw: object) -> tuple:
    """解析方法谱系节点（容错：非列表/无 name 元素跳过）。"""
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


def _parse_direction_disposition(
    raw: object,
) -> Optional[UserDirectionDisposition]:
    """解析用户方向处置（缺 verdict 返回 None，由门禁如实报缺处置）。"""
    if not isinstance(raw, dict):
        return None
    verdict = str(raw.get("verdict") or "").strip().lower()
    if not verdict:
        return None
    return UserDirectionDisposition(
        verdict=verdict,
        reason=str(raw.get("reason") or ""),
    )
