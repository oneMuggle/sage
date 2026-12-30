# ruff: noqa: UP006, UP007, UP035 — release/win7 Python 3.8 兼容
"""TEC M2 完成判定 Verifier 闸门（G6 — 完成判定无反作弊闸门）。

对标 ZCode 的 tool-less verifier：

- **tool-less** — verifier 不绑定任何工具，只把"目标 + 检查点证据"拼成 prompt
  交给 LLM 换一段文本。执行侧无法靠调用工具给自己补证据、伪造通过。
- **独立 max_tokens** — verifier 用自己的 token 预算 ``VERIFIER_MAX_TOKENS``，
  与目标执行本身的预算、以及全局 ``max_tokens`` 都无关。
- **可降级** — 没有可用 LLM 端点、或调用/解析失败时，一律回落检查点启发式判定，
  离线与 win7 气隔场景下目标仍能正常完成。

闸门语义：只有启发式判定（检查点全通过 或 完成度 >= 95%）为真时才会叫起 verifier
做**否决**。verifier 不能凭空把没达成的目标判成完成，避免 LLM 幻觉造成提前完成；
否决还需要 ``confidence >= VERIFIER_CONFIDENCE_THRESHOLD``，弱判断不否决。
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Optional

from backend.domain.autonomous_goals import Goal
from backend.services.checkpoint_manager import CheckpointReport

logger = logging.getLogger(__name__)

#: verifier 独立 token 预算 —— 与目标执行预算解耦。
VERIFIER_MAX_TOKENS = 1024

#: 低于该置信度的 verifier 判断不构成否决。
VERIFIER_CONFIDENCE_THRESHOLD = 0.6

#: 单条证据在 prompt 里最多展开的长度。
_MAX_EVIDENCE_CHARS = 200

#: 目标描述在 prompt 里最多展开的长度。
_MAX_DESCRIPTION_CHARS = 600

_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.DOTALL)
_FENCE_RE = re.compile(r"^```[a-zA-Z0-9]*\s*|\s*```$")


def heuristic_complete(checkpoint_report: CheckpointReport) -> bool:
    """检查点启发式完成判定 —— 全通过 或 完成度 >= 95% 视为完成。"""
    if checkpoint_report.total > 0 and checkpoint_report.passed == checkpoint_report.total:
        return True
    return checkpoint_report.progress_percentage >= 95.0


@dataclass
class VerifierVerdict:
    """verifier 对"目标是否真的达成"的判定结果。"""

    is_complete: bool
    confidence: float = 0.0
    reasoning: str = ""
    blocked_checks: List[str] = field(default_factory=list)
    source: str = "heuristic"  # llm | heuristic | failed

    def vetoes(self) -> bool:
        """是否构成对"已完成"判定的否决。"""
        return (
            self.source == "llm"
            and not self.is_complete
            and self.confidence >= VERIFIER_CONFIDENCE_THRESHOLD
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "is_complete": self.is_complete,
            "confidence": self.confidence,
            "reasoning": self.reasoning,
            "blocked_checks": list(self.blocked_checks),
            "source": self.source,
        }


def _clip(value: Any, limit: int = _MAX_EVIDENCE_CHARS) -> str:
    """把证据压成单行、限长的一行文本。"""
    text = "" if value is None else str(value)
    text = text.strip().replace("\n", " ")
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def build_verifier_prompt(goal: Goal, checkpoint_report: CheckpointReport) -> str:
    """构造完成审计清单 prompt（M2.3）。

    prompt 里给 verifier 的只有"目标要求"和"检查点证据"两样东西 ——
    不给它工具、不给它执行日志，verifier 只能就证据本身发表意见。
    """
    descriptions = {cp.id: cp.description for cp in goal.checkpoints}

    checklist: List[str] = []
    for result in checkpoint_report.results:
        mark = "通过" if result.passed else "未通过"
        requirement = _clip(descriptions.get(result.checkpoint_id, ""), 120) or "（未填写要求）"
        checklist.append(
            f"- [{mark}] {result.checkpoint_id}"
            f"｜要求：{requirement}"
            f"｜期望：{_clip(result.expected_value, 120)}"
            f"｜实际：{_clip(result.actual_value)}"
        )
        if result.error_message:
            checklist.append(f"    错误：{_clip(result.error_message)}")
    if not checklist:
        checklist.append("- （该目标没有检查点证据）")

    rounds: List[str] = []
    for record in goal.rounds[-3:]:
        line = (
            f"- 第 {record.round_number} 轮：任务成功 "
            f"{record.tasks_succeeded}/{record.tasks_executed}"
        )
        # v57：证据窗口 —— 工具活动 / 上轮复核 / 门禁失败进 prompt
        # （有界：每项限长，仍只回看最近 3 轮）。
        if not record.tool_activity:
            line += "，本轮无工具动作"
        if record.verifier_verdict:
            line += f"，上轮复核：{_clip(record.verifier_verdict, 24)}"
        if record.gate_failure:
            gate_cmd = record.gate_failure.get("command", "")
            line += f"，门禁失败：{_clip(gate_cmd, 80)}"
        if record.error_message:
            line += f"，错误：{_clip(record.error_message, 120)}"
        rounds.append(line)
    if not rounds:
        rounds.append("- （尚无历史轮次）")

    # v56：完成契约五字段（非空项）是判定依据的一部分；G20 增 evidence。
    contract_lines: List[str] = []
    contract = getattr(goal, "contract", None)
    if contract is not None and not contract.is_empty():
        for field_name, label in (
            ("outcome", "成果"),
            ("verification", "验收依据"),
            ("constraints", "约束"),
            ("boundaries", "边界"),
            ("stop_when", "停损条件"),
            ("evidence", "外部证据"),
        ):
            value = (getattr(contract, field_name) or "").strip()
            if value:
                contract_lines.append(f"- {label}：{_clip(value, 200)}")
    contract_section = (
        "\n## 完成契约\n" + "\n".join(contract_lines) + "\n"
        if contract_lines
        else "\n"
    )

    # v56 A3：无检查点目标 —— 指引 verifier 依据目标描述/契约与轮次证据判定。
    no_checkpoint_rule = ""
    if checkpoint_report.total == 0:
        no_checkpoint_rule = (
            "6. 该目标没有配置检查点：请依据「目标」描述（及完成契约）与"
            "最近轮次的执行证据判定是否真正达成；证据不足以支撑时判 incomplete。\n"
        )

    return f"""你是自主目标的完成度审计员。请只依据下面给出的证据，判断该目标是否真的达成。

## 目标
- 名称：{_clip(goal.name, 120)}
- 描述：{_clip(goal.description, _MAX_DESCRIPTION_CHARS)}
- 当前轮次：{goal.current_round}
- 检查点完成度：{checkpoint_report.progress_percentage:.1f}%（通过 {checkpoint_report.passed}/{checkpoint_report.total}）
{contract_section}
## 检查点审计清单
{chr(10).join(checklist)}

## 最近轮次
{chr(10).join(rounds)}

## 判定规则
1. 逐条核对审计清单：证据是否真的支撑目标描述里的要求。
2. 只有当所有实质性要求都被证据支撑时才判 complete；缺任何一条都判 incomplete。
3. 若某检查点形式上通过，但证据与目标要求明显不符（例如目标要求"实现功能"，
   而证据只是一个空壳文件或桩实现），判 incomplete，并把该检查点 id 写进 blocked_checks。
4. 若证据不足以判断，把 confidence 给到 0.6 以下 —— 弱判断不会否决完成判定。
5. 不要因为"看起来差不多"就判 complete。
{no_checkpoint_rule}
只输出下面这个 JSON，不要任何额外文字：
{{"is_complete": true, "confidence": 0.0, "reasoning": "一句话理由", "blocked_checks": []}}"""


def _parse_verdict(raw: str, fallback: VerifierVerdict) -> VerifierVerdict:
    """解析 verifier 的 JSON 响应；解析不出来就用兜底判定。"""
    text = (raw or "").strip()
    text = _FENCE_RE.sub("", text).strip()

    payload: Any = None
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        match = _JSON_OBJECT_RE.search(text)
        if match:
            try:
                payload = json.loads(match.group(0))
            except (TypeError, ValueError):
                payload = None

    if not isinstance(payload, dict):
        # v57：解析失败独立来源 —— 判定仍回落启发式（fail-open：不否决、
        # 无检查点路径也不据此完成），但 source 标记 parse-failed 供调用方
        # 与「调用失败」分开计数/熔断。
        logger.warning("GoalVerifier: 无法解析 verifier 响应，回落启发式判定")
        return replace(
            fallback,
            source="parse-failed",
            confidence=0.0,
            reasoning="verifier 响应无法解析（非 JSON），回落检查点启发式",
        )

    blocked_checks = []
    raw_checks = payload.get("blocked_checks")
    if isinstance(raw_checks, list):
        blocked_checks = [str(item).strip() for item in raw_checks if str(item).strip()]

    return VerifierVerdict(
        is_complete=bool(payload.get("is_complete")),
        confidence=_clamp_confidence(payload.get("confidence")),
        reasoning=str(payload.get("reasoning") or "").strip(),
        blocked_checks=blocked_checks,
        source="llm",
    )


def _clamp_confidence(value: Any) -> float:
    """把置信度归一到 [0, 1]，认不出就当 0.5。"""
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.5
    return max(0.0, min(1.0, confidence))


class GoalVerifier:
    """tool-less 完成审计器 —— 目标是否达成的独立闸门。"""

    def __init__(
        self,
        llm_client: Optional[Any] = None,
        max_tokens: int = VERIFIER_MAX_TOKENS,
    ) -> None:
        self._llm_client = llm_client
        self._max_tokens = max_tokens

    async def verify(
        self,
        goal: Goal,
        checkpoint_report: CheckpointReport,
    ) -> VerifierVerdict:
        """审计目标是否真的达成；任何异常都降级为启发式判定。"""
        heuristic = heuristic_complete(checkpoint_report)
        fallback = VerifierVerdict(
            is_complete=heuristic,
            confidence=1.0 if heuristic else 0.0,
            reasoning=(
                f"检查点启发式：{checkpoint_report.passed}/{checkpoint_report.total} 通过"
            ),
            source="heuristic",
        )

        client = self._llm_client if self._llm_client is not None else self._build_client()
        if client is None:
            logger.info("GoalVerifier: 没有可用 LLM 端点，按检查点启发式判定")
            return fallback

        prompt = build_verifier_prompt(goal, checkpoint_report)
        raw = await self._complete(prompt, client)
        if raw is None:
            # 调用失败：既没拿到判定，也没有 next_action 可指引下一轮。
            # 标记 source="failed" 交给调用方按 fail-closed 收口；
            # 响应本身解析不出来（坏 JSON）回落启发式判定并标记
            # source="parse-failed"（v57：与调用失败分开计数，语义保持 fail-open）。
            return VerifierVerdict(
                is_complete=heuristic,
                confidence=0.0,
                reasoning="verifier 调用失败，未取得判定",
                blocked_checks=[],
                source="failed",
            )
        return _parse_verdict(raw, fallback)

    async def _complete(self, prompt: str, client: Any) -> Optional[str]:
        """调用 verifier；主路径失败再退化一次普通客户端，全失败返回 None。"""
        from backend.orchestration.llm_factory import complete_utility

        try:
            return await complete_utility(
                prompt,
                task_type="classification",
                llm_client=client,
            )
        except Exception as exc:  # noqa: BLE001 — 任何异常都退一次普通客户端
            logger.warning("GoalVerifier: verifier 调用失败，退回普通客户端: %s", exc)

        try:
            return await complete_utility(prompt, task_type="classification")
        except Exception as exc:  # noqa: BLE001 — 两次都失败就回落启发式
            logger.warning("GoalVerifier: verifier 兜底调用也失败: %s", exc)
            return None

    def _build_client(self) -> Optional[Any]:
        """构建 verifier 专用客户端 —— 独立 max_tokens，不吃目标执行预算。"""
        from backend.orchestration.llm_factory import build_utility_llm_client

        client = build_utility_llm_client(task_type="classification")
        if client is None:
            return None
        config = getattr(client, "config", None)
        if config is None:
            return client
        try:
            client.config = replace(config, max_tokens=self._max_tokens)
        except (TypeError, ValueError) as exc:
            logger.warning("GoalVerifier: 无法覆盖 max_tokens，沿用默认预算: %s", exc)
        return client
