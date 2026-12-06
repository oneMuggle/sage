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
    IdeationSession,
    IdeationTurn,
    RQBrief,
    SeedLiterature,
    UserIntent,
)
from backend.research_ideation.store import IdeationSessionRepository

log = logging.getLogger(__name__)

_MAX_TURNS = 10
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
    '  "user_intent": "exploratory 或 goal_oriented"\n'
    "}\n"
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
    ) -> IdeationSession:
        """开始一次新的选题对话，返回包含首轮 agent 响应的 session。"""
        session_id = uuid.uuid4()
        session = IdeationSession(
            id=session_id,
            workspace_id=workspace_id,
            status=UserIntent.EXPLORING,
            initial_direction=initial_direction,
            turns=(),
            brief=None,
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
                f"Maximum turns ({session.max_turns}) reached; call finalize()"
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
        )
