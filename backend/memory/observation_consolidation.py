"""M3 观察层整合：triage 分流 + attach / refine / create 编排。

对标 Hindsight 的 consolidation：
- ``attach``（restates）：新事实只是重申已有观察 → 只挂证据（proof_count+1），
  **不调 LLM**；
- ``refine``（change）：新事实改变/否定/补充了某条观察 → LLM 重写信念文本并
  保留演进史（「此前认为…，现更正为…」），旧文本写 observation_history；
  LLM 不可用/失败时退化为 attach（挂证据并标 stale，待下轮整合）；
- ``create``（new）：无相关观察 → 新建观察（内容 = 事实文本，证据 = 该事实）。

triage 分流（deterministic，复用 conflict 的三带阈值与否定极性）：
- 字面 ≥ 0.97 且否定极性相同 → attach；
- 字面 [0.78, 0.97)（或 ≥0.97 但否定翻转）→ refine；
- 语义嵌入器可用时，余弦 ≥ 0.93 → refine；
- 其余 → create。
可选 ``judge`` 钩子（本地小模型/LLM 的 typed 判断）在字面中等相似带做二次确认，
失败/非法输出一律回退确定性判定 —— triage 只决定能不能省 LLM 调用，
绝不成为唯一路径。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any, Awaitable, Callable, Dict, List, Optional

from backend.memory.conflict import (
    NOOP_THRESHOLD,
    SEMANTIC_UPDATE_THRESHOLD,
    UPDATE_THRESHOLD,
    _cosine_similarity,
    _negation_flipped,
)
from backend.memory.observation import is_stale  # noqa: F401 — 供调用方转出

logger = logging.getLogger(__name__)

KIND_ATTACH = "attach"
KIND_REFINE = "refine"
KIND_CREATE = "create"

#: 观察文本上限（LLM 重写结果的硬截断）
MAX_OBSERVATION_CHARS = 300

#: 可选 judge 钩子的咨询带：字面相似度落在此区间时问一问（便宜判断）
_JUDGE_LOW = 0.50

_REFINE_PROMPT = """你是记忆整合助手。下面有一条已有观察（去重后的信念）、它的演进史和一条新事实。
新事实与旧观察相关，并且改变、否定或补充了旧观察。请：
1. 把观察重写为一条更准确、完整的中文信念（不超过 200 字）；
2. 如果新事实否定了旧内容，保留演进史（例如「此前认为……，现已更正为……」）；
3. 只输出重写后的观察文本，不要解释、不要加引号。

旧观察：{old}
演进史（最近）：{history}
新事实：{fact}"""


@dataclass
class TriageDecision:
    kind: str  # attach | refine | create
    observation_id: Optional[str] = None
    similarity: float = 0.0
    reason: str = ""


def _literal_similarity(a: str, b: str) -> float:
    return SequenceMatcher(None, a or "", b or "").ratio()


def triage_fact(content: str, candidates: List[Dict[str, Any]]) -> TriageDecision:
    """确定性 triage：把一条事实分流到 attach / refine / create。"""
    if not content or not candidates:
        return TriageDecision(KIND_CREATE, reason="no_candidates")
    best_id: Optional[str] = None
    best_sim = 0.0
    for cand in candidates:
        sim = _literal_similarity(content, cand.get("content", ""))
        if sim > best_sim:
            best_sim, best_id = sim, cand.get("id")
    if best_id is None:
        return TriageDecision(KIND_CREATE, reason="no_match")
    target = next(c for c in candidates if c.get("id") == best_id)
    flipped = _negation_flipped(content, target.get("content", ""))
    if best_sim >= NOOP_THRESHOLD and not flipped:
        return TriageDecision(
            KIND_ATTACH, best_id, best_sim, reason="literal_restates"
        )
    if best_sim >= UPDATE_THRESHOLD:
        return TriageDecision(
            KIND_REFINE,
            best_id,
            best_sim,
            reason="negation_flip" if flipped else "literal_change",
        )
    return TriageDecision(
        KIND_CREATE, best_id, best_sim, reason="below_threshold"
    )


def _semantic_triage(
    content: str, candidates: List[Dict[str, Any]], embedder: Any
) -> Optional[TriageDecision]:
    """语义带：余弦 ≥ 0.93 的最高分候选 → refine。不可用/异常返回 None。"""
    if embedder is None or not getattr(embedder, "is_semantic", False):
        return None
    if not candidates:
        return None
    try:
        q = embedder.encode(content)
        batch = embedder.encode_batch(
            [str(c.get("content", ""))[:300] for c in candidates]
        )
    except Exception as exc:  # noqa: BLE001 — 嵌入失败按无语义路处理
        logger.debug("观察语义 triage 嵌入失败: %s", exc)
        return None
    if len(batch) != len(candidates):
        return None
    best_id, best_sim = None, 0.0
    for cand, vec in zip(candidates, batch):  # noqa: B905 — py3.8 兼容
        sim = _cosine_similarity(q, vec)
        if sim > best_sim:
            best_sim, best_id = sim, cand.get("id")
    if best_id is not None and best_sim >= SEMANTIC_UPDATE_THRESHOLD:
        return TriageDecision(KIND_REFINE, best_id, best_sim, reason="semantic_change")
    return None


JudgeFn = Callable[[str, str], Awaitable[Optional[str]]]
CompleteFn = Callable[[str], Awaitable[str]]


class ObservationConsolidator:
    """把一组同归属事实整合进观察层（attach / refine / create）。"""

    def __init__(
        self,
        store: Any,
        *,
        complete: Optional[CompleteFn] = None,
        embedder: Any = None,
        judge: Optional[JudgeFn] = None,
    ):
        self.store = store
        self.complete = complete
        self.embedder = embedder
        self.judge = judge

    async def _triage(
        self, content: str, candidates: List[Dict[str, Any]]
    ) -> TriageDecision:
        decision = triage_fact(content, candidates)
        if decision.kind != KIND_CREATE:
            return decision
        # 语义带（嵌入器可用时）
        sem = _semantic_triage(content, candidates, self.embedder)
        if sem is not None:
            return sem
        # 可选 judge：字面中等相似带二次确认（restates → attach / changes → refine）
        if (
            self.judge is not None
            and decision.observation_id is not None
            and _JUDGE_LOW <= decision.similarity < UPDATE_THRESHOLD
        ):
            target = next(
                (c for c in candidates if c.get("id") == decision.observation_id), None
            )
            if target is not None:
                try:
                    verdict = await self.judge(content, target.get("content", ""))
                except Exception as exc:  # noqa: BLE001 — judge 失败回退确定性
                    logger.debug("观察 triage judge 失败: %s", exc)
                    verdict = None
                verdict = (verdict or "").strip().lower()
                if verdict == "restates":
                    return TriageDecision(
                        KIND_ATTACH,
                        target.get("id"),
                        decision.similarity,
                        reason="judge_restates",
                    )
                if verdict == "changes":
                    return TriageDecision(
                        KIND_REFINE,
                        target.get("id"),
                        decision.similarity,
                        reason="judge_changes",
                    )
        return decision

    async def _rewrite(
        self, old_content: str, history: List[Dict[str, Any]], fact_content: str
    ) -> Optional[str]:
        """LLM 重写观察文本（保留演进史）；不可用/失败返回 None。"""
        if self.complete is None:
            return None
        history_text = (
            "；".join(str(h.get("content", ""))[:120] for h in history[:2]) or "（无）"
        )
        prompt = _REFINE_PROMPT.format(
            old=old_content[:400],
            history=history_text,
            fact=fact_content[:300],
        )
        try:
            rewritten = (await self.complete(prompt) or "").strip()
        except Exception as exc:  # noqa: BLE001 — LLM 失败回退 attach
            logger.debug("观察 refine LLM 重写失败: %s", exc)
            return None
        rewritten = rewritten.strip().strip('"').strip("'")
        if not rewritten:
            return None
        return rewritten[:MAX_OBSERVATION_CHARS]

    async def consolidate_group(
        self,
        facts: List[Dict[str, Any]],
        *,
        scope: str = "user",
        project_key: Optional[str] = None,
        agent_id: Optional[str] = None,
        category: Optional[str] = None,
        llm_budget: Optional[int] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, int]:
        """整合一组同归属事实。facts: [{id, content, created_at?}]，按
        created_at 升序处理（「最近陈述的才是当前值」）。

        ``agent_id`` 同时限定候选池：专家私有事实只与同专家私有观察整合
        （共享事实只与共享观察整合），绝不跨 agent 挂证据/改写。
        ``llm_budget`` 限制本轮 refine LLM 调用次数（超出退化为 attach+stale）；
        ``should_cancel`` 在每条事实前检查，为真则提前结束（剩余留待下轮）。
        """
        stats = {
            "created": 0,
            "refined": 0,
            "attached": 0,
            "skipped": 0,
            "llm_calls": 0,
            "pending_refine": 0,
        }
        ordered = sorted(
            [f for f in facts if f.get("id") and f.get("content")],
            key=lambda f: int(f.get("created_at") or 0),
        )
        if not ordered:
            return stats
        # agent 维度归属隔离：候选池只含同 agent（None=共享）的观察
        candidates = [
            c
            for c in self.store.list_active(
                200, scope=scope, project_key=project_key
            )
            if (c.get("agent_id") or None) == (agent_id or None)
        ]
        evidenced_ids = {
            str(i) for c in candidates for i in c.get("source_memory_ids", [])
        }
        for fact in ordered:
            if should_cancel is not None and should_cancel():
                break
            fact_id = str(fact["id"])
            fact_content = str(fact["content"]).strip()
            if fact_id in evidenced_ids:
                stats["skipped"] += 1
                continue
            decision = await self._triage(fact_content, candidates)
            quote = [{"memory_id": fact_id, "quote": fact_content[:120]}]
            if decision.kind == KIND_ATTACH and decision.observation_id:
                ok = self.store.attach_evidence(
                    decision.observation_id, [fact_id], quotes=quote
                )
                if ok:
                    stats["attached"] += 1
                    evidenced_ids.add(fact_id)
                    self._note_evidence(candidates, decision.observation_id, fact_id)
                else:
                    stats["skipped"] += 1
                continue
            if decision.kind == KIND_REFINE and decision.observation_id:
                target = next(
                    (c for c in candidates if c.get("id") == decision.observation_id),
                    None,
                )
                rewritten = None
                within_budget = llm_budget is None or stats["llm_calls"] < llm_budget
                if target is not None and within_budget:
                    history = self.store.list_history(decision.observation_id, 2)
                    rewritten = await self._rewrite(
                        str(target.get("content", "")), history, fact_content
                    )
                    if rewritten is not None:
                        stats["llm_calls"] += 1
                if rewritten is not None:
                    ok = self.store.refine(
                        decision.observation_id,
                        rewritten,
                        source_memory_ids=[fact_id],
                        source_quotes=quote,
                    )
                    if ok:
                        stats["refined"] += 1
                        evidenced_ids.add(fact_id)
                        target["content"] = rewritten
                        self._note_evidence(
                            candidates, decision.observation_id, fact_id
                        )
                    else:
                        stats["skipped"] += 1
                    continue
                # 无 LLM / 重写失败：退化 attach（挂证据 + 标 stale，待下轮整理）
                ok = self.store.attach_evidence(
                    decision.observation_id, [fact_id], quotes=quote
                )
                if ok:
                    stats["attached"] += 1
                    stats["pending_refine"] += 1
                    evidenced_ids.add(fact_id)
                    self._note_evidence(candidates, decision.observation_id, fact_id)
                else:
                    stats["skipped"] += 1
                continue
            # create：新观察（内容 = 事实文本，证据 = 该事实）
            obs_id = self.store.create(
                fact_content,
                scope=scope,
                project_key=project_key,
                agent_id=agent_id,
                category=category,
                source_memory_ids=[fact_id],
                source_quotes=quote,
            )
            stats["created"] += 1
            evidenced_ids.add(fact_id)
            candidates.append(
                {
                    "id": obs_id,
                    "content": fact_content,
                    "proof_count": 1,
                    "source_memory_ids": [fact_id],
                    "last_evidence_at": None,
                    "updated_at": None,
                }
            )
        return stats

    @staticmethod
    def _note_evidence(
        candidates: List[Dict[str, Any]], obs_id: str, fact_id: str
    ) -> None:
        """在内存候选池同步挂证据，后续事实的 triage 能看到最新证据集合。"""
        for cand in candidates:
            if cand.get("id") == obs_id:
                ids = list(cand.get("source_memory_ids") or [])
                if fact_id not in ids:
                    ids.append(fact_id)
                cand["source_memory_ids"] = ids
                cand["proof_count"] = len(ids)
                return


__all__ = [
    "KIND_ATTACH",
    "KIND_CREATE",
    "KIND_REFINE",
    "MAX_OBSERVATION_CHARS",
    "ObservationConsolidator",
    "TriageDecision",
    "is_stale",
    "triage_fact",
]
