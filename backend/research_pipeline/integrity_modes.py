"""Integrity Gate 7 模式失败清单检查器。

基于 Lu et al. (2026, Nature 651:914-919) 的 AI 科研失败模式分类，
对论文草稿进行 7 个维度的完整性检查。每个模式由 LLM 独立判定
PASS / FAIL / SUSPECTED。

与 ``literature/integrity.py`` 的区别：
- ``integrity.py`` 做**跨产物一致性审计**（引用键解析、claim 核验结论、元数据一致性）
- ``integrity_modes.py`` 做**内容质量检查**（方法论是否合理、结果是否可能幻觉等）

两者互补，共同构成完整的完整性门禁。

阶段用法：
- **Stage 2.5（PRE_INTEGRITY）**：写作完成后、进入审稿前，运行 7 模式检查
- **Stage 4.5（POST_INTEGRITY）**：修订完成后、导出前，重跑 7 模式检查

每个模式可独立调用（``check_single_mode``），也可批量调用（``run_all_modes``）。
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple

from .models import LLMCallable

#: 论文中的引用标记格式（与写作/文献侧一致）。
CITE_RE = re.compile(r"\[cite:([A-Za-z0-9_-]+)\]")

#: 每个模式 prompt 统一追加的严格 JSON 判定协议。
_VERDICT_PROTOCOL = (
    "\n\n请严格以 JSON 返回（不要 markdown 代码块）："
    '{"verdict": "PASS|FAIL|SUSPECTED", "reasoning": "<判定依据，引用草稿证据>"}'
)


class ModeVerdict(str, Enum):
    """单模式检查结果。"""

    PASS = "pass"
    FAIL = "fail"
    SUSPECTED = "suspected"


class FailureMode(str, Enum):
    """7 种 AI 科研失败模式（Lu et al. 2026）。"""

    M1 = "M1"
    M2 = "M2"
    M3 = "M3"
    M4 = "M4"
    M5 = "M5"
    M6 = "M6"
    M7 = "M7"


FAILURE_MODE_DESCRIPTIONS: Dict[FailureMode, str] = {
    FailureMode.M1: (
        "实现 bug 通过自审：代码中的逻辑错误被 AI 忽略或通过循环论证自洽，"
        "导致实验结果表面正确但实质有误。"
    ),
    FailureMode.M2: (
        "引用幻觉：论文引用了不存在的文献，或引用真实文献但断言其支持的内容"
        "与该文献实际内容不符。"
    ),
    FailureMode.M3: (
        "结果幻觉：论文报告的实验数据、统计结果或观察现象是虚构的，"
        "无法从描述的实验设置中合理推出。"
    ),
    FailureMode.M4: (
        "捷径依赖：方法论依赖数据集中的伪相关、标注偏差或环境特定特征，"
        "而非解决目标问题的本质方法，导致结果不可泛化。"
    ),
    FailureMode.M5: (
        "实现 bug 包装为洞察：将代码 bug 导致的异常结果重新解释为"
        "有意义的科学发现或新颖见解。"
    ),
    FailureMode.M6: (
        "方法论捏造：描述的研究方法、实验设置或数据处理流程与实际执行不符，"
        "或描述了无法复现的步骤。"
    ),
    FailureMode.M7: (
        "框架锁定：在研究早期阶段就固化了分析框架或假设空间，"
        "导致后续证据无法挑战既有方向，形成确认偏误。"
    ),
}

FAILURE_MODE_PROMPTS: Dict[FailureMode, str] = {
    FailureMode.M1: (
        "审查以下论文草稿中的方法实现描述，检查是否存在：\n"
        "- 逻辑上自相矛盾的步骤\n"
        "- 算法描述与实际预期输出不匹配\n"
        "- 缺少关键边界条件处理\n"
        "- 循环论证（用结果证明方法，再用方法证明结果）\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS（未发现明显实现 bug）/ FAIL（存在明确 bug）/ SUSPECTED（存在可疑之处但无法确定）"
    ),
    FailureMode.M2: (
        "审查以下论文的所有引用，检查：\n"
        "- 引用的文献是否真实存在（可验证的 DOI/arXiv ID）\n"
        "- 引用断言是否与被引文献的实际内容一致\n"
        "- 是否存在看似合理但实际是捏造的引用\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
    FailureMode.M3: (
        "审查以下论文报告的实验结果，检查：\n"
        "- 数值结果是否在合理范围内\n"
        "- 统计显著性声明是否有充分依据\n"
        "- 结果之间是否存在逻辑矛盾\n"
        "- 是否有过于完美的数据（可能暗示捏造）\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
    FailureMode.M4: (
        "审查以下论文的方法论，检查是否可能依赖捷径：\n"
        "- 数据泄露（训练集与测试集重叠）\n"
        "- 依赖数据集特定偏差而非通用特征\n"
        "- 评估指标与实际目标不一致\n"
        "- 结果对超参数过于敏感（暗示不稳定）\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
    FailureMode.M5: (
        "审查以下论文，检查是否存在将 bug 包装为洞察的情况：\n"
        "- 异常结果是否被过度解读为新颖发现\n"
        "- 是否用「出乎意料」来掩盖方法论缺陷\n"
        "- 「洞察」是否真正有科学价值，还是只是错误结果的合理化\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
    FailureMode.M6: (
        "审查以下论文的方法描述，检查是否可复现：\n"
        "- 实验设置是否完整（硬件、软件、参数）\n"
        "- 数据处理步骤是否清晰可重复\n"
        "- 是否有「黑箱」步骤未说明\n"
        "- 声称的执行结果是否与描述的方法一致\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
    FailureMode.M7: (
        "审查以下论文，检查是否存在框架锁定：\n"
        "- 是否只考虑了支持预设假设的证据\n"
        "- 是否忽略了相反方向的相关工作\n"
        "- 研究问题是否在早期就被不当限制\n"
        "- 是否存在确认偏误（只搜索支持性文献）\n\n"
        "论文内容：\n{paper_content}\n\n"
        "判定：PASS / FAIL / SUSPECTED"
    ),
}


@dataclass(frozen=True)
class ModeCheckResult:
    """单模式检查结果。"""

    mode: FailureMode
    verdict: ModeVerdict
    reasoning: str
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))  # noqa: UP017

    def to_dict(self) -> dict:
        return {
            "mode": self.mode.value,
            "verdict": self.verdict.value,
            "reasoning": self.reasoning,
            "checked_at": self.checked_at.isoformat(),
        }


@dataclass
class IntegrityModesReport:
    """7 模式检查报告。"""

    results: List[ModeCheckResult] = field(default_factory=list)
    paper_content: str = ""
    stage: str = ""  # "pre_integrity" / "post_integrity"
    #: 引用接地结果（确定性）：{"checked", "paper_count", "unknown_keys"}；None 表示未检查。
    grounding: Optional[Dict[str, object]] = None

    @property
    def passed(self) -> bool:
        """整体通过：无 FAIL 且引用接地无未知 key（至多允许 SUSPECTED，需人工审核）。"""
        if any(r.verdict == ModeVerdict.FAIL for r in self.results):
            return False
        if self.grounding:
            unknown = self.grounding.get("unknown_keys") or []
            if unknown:
                return False
        return True

    @property
    def has_suspected(self) -> bool:
        return any(r.verdict == ModeVerdict.SUSPECTED for r in self.results)

    @property
    def failures(self) -> List[ModeCheckResult]:
        return [r for r in self.results if r.verdict == ModeVerdict.FAIL]

    @property
    def suspected(self) -> List[ModeCheckResult]:
        return [r for r in self.results if r.verdict == ModeVerdict.SUSPECTED]

    def to_dict(self) -> dict:
        return {
            "stage": self.stage,
            "passed": self.passed,
            "has_suspected": self.has_suspected,
            "failure_count": len(self.failures),
            "suspected_count": len(self.suspected),
            "results": [r.to_dict() for r in self.results],
            "grounding": self.grounding,        }


def build_prompt(mode: FailureMode, paper_content: str) -> str:
    """构建单模式的检查 prompt（含严格 JSON 判定协议）。"""
    template = FAILURE_MODE_PROMPTS.get(mode)
    if template is None:
        raise ValueError(f"未知失败模式: {mode}")
    return template.format(paper_content=paper_content) + _VERDICT_PROTOCOL


def _strip_json_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if lines and lines[0].strip().lower() in ("```", "```json"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_verdict_detail(raw: str) -> Tuple[ModeVerdict, str]:
    """严格 JSON 解析：返回 (verdict, reasoning)。

    仅接受 ``{"verdict": ..., "reasoning": ...}`` 形状（容忍 ```json 围栏）；
    其余情况一律 SUSPECTED，reasoning 以 ``parse_error: `` 前缀标记，
    不再对整段文本做子串匹配（旧行为会把输出里任意 "PASS" 判成通过）。
    """
    text = (raw or "").strip()
    fallback = f"parse_error: {text[:500]}" if text else "parse_error: 空响应"
    try:
        data = json.loads(_strip_json_fence(text))
    except (json.JSONDecodeError, TypeError):
        return ModeVerdict.SUSPECTED, fallback
    if not isinstance(data, dict):
        return ModeVerdict.SUSPECTED, fallback
    raw_verdict = str(data.get("verdict") or "").strip().upper()
    reasoning = str(data.get("reasoning") or "").strip()
    try:
        verdict = ModeVerdict(raw_verdict.lower())
    except ValueError:
        return (
            ModeVerdict.SUSPECTED,
            f"parse_error(unknown verdict {raw_verdict!r}): {reasoning or fallback}",
        )
    return verdict, reasoning or fallback


def parse_verdict(raw: str) -> ModeVerdict:
    """从 LLM 原始输出解析 verdict（严格 JSON 协议，见 ``parse_verdict_detail``）。"""
    return parse_verdict_detail(raw)[0]


def extract_cite_keys(text: str) -> Tuple[str, ...]:
    """按出现顺序提取 [cite:key] 并去重。"""
    seen = set()
    keys = []
    for match in CITE_RE.finditer(text or ""):
        key = match.group(1)
        if key in seen:
            continue
        seen.add(key)
        keys.append(key)
    return tuple(keys)


def check_citation_grounding(
    paper_content: str, paper_keys: Sequence[str]
) -> Dict[str, object]:
    """确定性引用接地：草稿中的 [cite:key] 必须全部落在护照文献池内。"""
    allowed = set(paper_keys or ())
    unknown = [key for key in extract_cite_keys(paper_content) if key not in allowed]
    return {
        "checked": True,
        "paper_count": len(allowed),
        "unknown_keys": unknown,
    }


async def check_single_mode(
    mode: FailureMode,
    paper_content: str,
    llm_judge: Optional[LLMCallable] = None,
) -> ModeCheckResult:
    """执行单模式检查。

    Parameters
    ----------
    mode
        要检查的失败模式。
    paper_content
        论文草稿内容。
    llm_judge
        LLM 判定函数，接受 prompt 字符串、异步返回 verdict 字符串。
        若为 None，则默认返回 SUSPECTED（需人工审核）。
    """
    prompt = build_prompt(mode, paper_content)
    if llm_judge is None:
        return ModeCheckResult(
            mode=mode,
            verdict=ModeVerdict.SUSPECTED,
            reasoning="未提供 LLM judge，需人工审核",
        )
    try:
        raw_response = await llm_judge(prompt)
    except Exception as exc:  # noqa: BLE001
        return ModeCheckResult(
            mode=mode,
            verdict=ModeVerdict.SUSPECTED,
            reasoning=f"判定调用失败，需人工审核: {exc}",
        )
    verdict, reasoning = parse_verdict_detail(raw_response)
    return ModeCheckResult(
        mode=mode,
        verdict=verdict,
        reasoning=reasoning,
    )


async def run_all_modes(
    paper_content: str,
    stage: str = "",
    llm_judge: Optional[LLMCallable] = None,
    paper_keys: Optional[Sequence[str]] = None,
) -> IntegrityModesReport:
    """运行全部 7 模式检查。

    7 个模式并行判定，缩短整体耗时。

    Parameters
    ----------
    paper_content
        论文草稿内容。
    stage
        检查阶段（"pre_integrity" / "post_integrity"）。
    llm_judge
        LLM 判定函数。若为 None，所有模式返回 SUSPECTED。
    paper_keys
        护照文献池的 paper_key 列表；提供时做确定性引用接地，
        未知引用会使整体未通过（不依赖 LLM）。None 表示跳过接地。
    """
    results = list(
        await asyncio.gather(
            *(
                check_single_mode(mode, paper_content, llm_judge)
                for mode in FailureMode
            )
        )
    )
    grounding = (
        check_citation_grounding(paper_content, paper_keys)
        if paper_keys is not None
        else None
    )
    return IntegrityModesReport(
        results=results,
        paper_content=paper_content,
        stage=stage,
        grounding=grounding,
    )


__all__ = [
    "CITE_RE",
    "FAILURE_MODE_DESCRIPTIONS",
    "FAILURE_MODE_PROMPTS",
    "FailureMode",
    "IntegrityModesReport",
    "ModeCheckResult",
    "ModeVerdict",
    "build_prompt",
    "check_citation_grounding",
    "check_single_mode",
    "extract_cite_keys",
    "parse_verdict",
    "parse_verdict_detail",
    "run_all_modes",
]
