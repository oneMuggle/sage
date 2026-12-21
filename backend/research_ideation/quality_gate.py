"""选题质量门禁（P2-3）：可证伪性结构检查 + naive baseline 审计 + 三轴评分接地。

纯函数、不调 LLM。LLM 只负责**产出候选内容**（最小实验、指标方向、承重变量、
负控、三轴评分与证据），本模块负责**确定性判定**：

- 结构完整性：缺最小实验 / 缺指标 / 方向非法 / 承重变量未具名 / 缺负控；
- 负控是否**重言式**（负控干预的就是承重变量本身 → 什么也测不出来）；
- 预测是否**已被证伪**（仅当 ``executed=True`` 且实测方向与预期相反）；
- 三轴评分是否有**逐字证据接地**；A≤2 或 C≤2 → borderline 封顶。

阻塞策略（与对标调研一致）：**只有已执行预测的失败才阻塞**，结构问题仅提示，
避免 LLM 输出格式抖动把整条流水线卡死。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

from .models import (
    FalsificationPrediction,
    IdeaQualityAxis,
    IdeationTurn,
    RQBrief,
)

#: 合法的指标方向
DIRECTIONS = ("increase", "decrease", "no_change")

#: 评分轴（必须齐全）
REQUIRED_AXES = ("A", "B", "C")

#: 泛称——不构成"具名变量"
_GENERIC_VARIABLES = frozenset(
    {
        "方法",
        "模型",
        "参数",
        "算法",
        "系统",
        "技术",
        "配置",
        "方案",
        "策略",
        "效果",
        "因素",
        "变量",
        "条件",
        "method",
        "model",
        "parameter",
        "algorithm",
        "system",
        "technique",
        "config",
        "configuration",
        "approach",
        "strategy",
        "factor",
        "variable",
    }
)

#: "移除/关闭"类动词——负控含这些动词且提到承重变量本身 → 重言式负控
_REMOVAL_VERBS = (
    "去掉",
    "移除",
    "去除",
    "置零",
    "归零",
    "设为0",
    "设为 0",
    "关闭",
    "不启用",
    "禁用",
    "撤掉",
    "remove",
    "disable",
    "turn off",
    "set to zero",
    "without",
)

#: 方向近义词 → 规范方向（先精确后包含）
_DIRECTION_ALIASES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "no_change",
        (
            "no_change",
            "no change",
            "不变",
            "无变化",
            "没有变化",
            "持平",
            "flat",
            "none",
            "unchanged",
        ),
    ),
    (
        "increase",
        (
            "increase",
            "上升",
            "增加",
            "变大",
            "提高",
            "提升",
            "up",
            "higher",
            "more",
            "greater",
            "rise",
        ),
    ),
    (
        "decrease",
        (
            "decrease",
            "下降",
            "减少",
            "变小",
            "降低",
            "down",
            "lower",
            "less",
            "fall",
        ),
    ),
)

_WS_RE = re.compile(r"\s+")


# ── 数据结构 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GateIssue:
    """门禁判定条目。``blocking=True`` 表示阻塞阶段推进。"""

    code: str
    message: str
    blocking: bool = False
    subject: str = ""


@dataclass(frozen=True)
class FalsificationCheck:
    """可证伪性判定汇总。"""

    issues: Tuple[GateIssue, ...] = ()
    prediction_count: int = 0

    @property
    def blocking(self) -> bool:
        return any(issue.blocking for issue in self.issues)

    @property
    def ok(self) -> bool:
        return not self.issues


@dataclass(frozen=True)
class IdeaQualityCheck:
    """选题质量评分判定汇总。"""

    issues: Tuple[GateIssue, ...] = ()
    verdict: str = "unrated"  # strong | normal | borderline | unrated
    scores: Tuple[Tuple[str, int], ...] = ()

    @property
    def blocking(self) -> bool:
        return any(issue.blocking for issue in self.issues)


@dataclass(frozen=True)
class QualityReport:
    """选题质量门禁总报告。"""

    falsification: FalsificationCheck = field(default_factory=FalsificationCheck)
    naive_baseline: Tuple[GateIssue, ...] = ()
    idea_quality: IdeaQualityCheck = field(default_factory=IdeaQualityCheck)
    #: M2 P1-4：IdeaSpark 式契约（全部 advisory）。
    bottleneck: Tuple[GateIssue, ...] = ()
    user_direction: Tuple[GateIssue, ...] = ()
    method_lineage: Tuple[GateIssue, ...] = ()

    @property
    def issues(self) -> Tuple[GateIssue, ...]:
        return (
            self.falsification.issues
            + self.naive_baseline
            + self.idea_quality.issues
            + self.bottleneck
            + self.user_direction
            + self.method_lineage
        )

    @property
    def blocking(self) -> bool:
        return self.falsification.blocking or self.idea_quality.blocking

    @property
    def verdict(self) -> str:
        """总体结论：blocked / borderline / unrated / advisory / pass。"""
        if self.blocking:
            return "blocked"
        if self.idea_quality.verdict in ("borderline", "unrated"):
            return self.idea_quality.verdict
        return "advisory" if self.issues else "pass"


# ── 文本归一化 ──────────────────────────────────────────────────────────────


def _normalize_text(value: str) -> str:
    """空白折叠，用于逐字比对。"""
    return _WS_RE.sub(" ", value or "").strip()


def _normalize_direction(value: str) -> str:
    """把方向表述归一成 ``increase`` / ``decrease`` / ``no_change``（无法识别返回空）。"""
    text = _normalize_text(value).lower()
    if text in DIRECTIONS:
        return text
    for canonical, aliases in _DIRECTION_ALIASES:
        if text in aliases:
            return canonical
    for canonical, aliases in _DIRECTION_ALIASES:
        for alias in sorted(aliases, key=len, reverse=True):
            if alias in text:
                return canonical
    return ""


def _is_grounded(evidence: str, source_text: str) -> bool:
    """证据是否在原文中逐字命中（空白折叠后比较）。"""
    snippet = _normalize_text(evidence)
    if not snippet:
        return False
    return snippet in _normalize_text(source_text)


def _is_named_variable(variable: str) -> bool:
    """承重变量是否"具名"（非空、非泛称、非单字占位）。"""
    text = _normalize_text(variable).lower()
    if not text:
        return False
    if text in _GENERIC_VARIABLES:
        return False
    if len(text) == 1 and "一" <= text <= "鿿":
        return False
    return True


def _mentions_variable(text: str, variable: str) -> bool:
    """文本是否提到了指定变量（整串包含或多词全命中）。"""
    if variable in text:
        return True
    tokens = [token for token in variable.split() if len(token) >= 3]
    if not tokens:
        return False
    text_tokens = set(text.split())
    return all(token in text_tokens for token in tokens)


def _is_tautological_control(control: str, variable: str) -> bool:
    """负控是否重言式：干预的正是承重变量本身。"""
    text = _normalize_text(control).lower()
    var = _normalize_text(variable).lower()
    if not text or not var:
        return False
    if not _mentions_variable(text, var):
        return False
    return any(verb in text for verb in _REMOVAL_VERBS)


# ── 门禁判定 ────────────────────────────────────────────────────────────────


def falsification_structure_check(
    prediction: FalsificationPrediction,
) -> Tuple[GateIssue, ...]:
    """单条可证伪性预测的结构检查（含重言式负控检测）。

    结构问题一律**不阻塞**——只有已执行预测的观测问题才阻塞。
    """
    issues: List[GateIssue] = []
    if not _normalize_text(prediction.minimal_experiment):
        issues.append(GateIssue("missing_experiment", "缺少最小实验：未说明怎样才算被推翻"))
    if not _normalize_text(prediction.metric):
        issues.append(GateIssue("missing_metric", "缺少观测指标"))
    if not _normalize_direction(prediction.expected_direction):
        issues.append(
            GateIssue(
                "invalid_direction",
                f"指标方向非法: {prediction.expected_direction!r}",
            )
        )
    if not _is_named_variable(prediction.load_bearing_variable):
        issues.append(GateIssue("unnamed_load_bearing", "承重变量未具名：必须是具体变量而非泛称"))
    if not _normalize_text(prediction.negative_control):
        issues.append(GateIssue("missing_control", "缺少负控"))
    elif _is_tautological_control(
        prediction.negative_control, prediction.load_bearing_variable
    ):
        issues.append(
            GateIssue("tautological_control", "负控重言式：负控干预的就是承重变量本身")
        )
    return tuple(issues)


def _observation_issues(
    prediction: FalsificationPrediction, subject: str
) -> List[GateIssue]:
    """已执行预测的观测判定（唯一会阻塞的两类问题）。"""
    if not prediction.executed:
        return []
    observed = _normalize_direction(prediction.observed_direction)
    if not observed:
        return [
            GateIssue(
                "missing_observation",
                "预测标记为已执行但缺少实测方向",
                True,
                subject,
            )
        ]
    expected = _normalize_direction(prediction.expected_direction)
    if expected and observed != expected:
        return [
            GateIssue(
                "falsified",
                f"预测已被证伪：预期 {expected}，实测 {observed}",
                True,
                subject,
            )
        ]
    return []


def check_falsification(brief: RQBrief) -> FalsificationCheck:
    """汇总整份 brief 的可证伪性判定。"""
    predictions = brief.falsification_predictions
    if not predictions:
        return FalsificationCheck(
            issues=(
                GateIssue(
                    "no_falsification_prediction",
                    "缺少可证伪性预测：未说明怎样才算被推翻",
                ),
            ),
            prediction_count=0,
        )
    issues: List[GateIssue] = []
    for index, prediction in enumerate(predictions):
        subject = f"prediction[{index}]"
        for issue in falsification_structure_check(prediction):
            issues.append(GateIssue(issue.code, issue.message, issue.blocking, subject))
        issues.extend(_observation_issues(prediction, subject))
    return FalsificationCheck(issues=tuple(issues), prediction_count=len(predictions))


def check_naive_baseline(brief: RQBrief) -> Tuple[GateIssue, ...]:
    """naive baseline 审计（提示级，不阻塞）。"""
    baseline = brief.naive_baseline
    if baseline is None:
        return (
            GateIssue(
                "missing_naive_baseline",
                "缺少 naive baseline：未回答最朴素的版本是什么、为什么它已经不行",
            ),
        )
    issues: List[GateIssue] = []
    if not _normalize_text(baseline.naive_approach):
        issues.append(GateIssue("missing_naive_approach", "naive baseline 缺少具体做法"))
    if not _normalize_text(baseline.why_insufficient):
        issues.append(
            GateIssue("missing_naive_rationale", "naive baseline 缺少「为什么它已经不行」的理由")
        )
    return tuple(issues)


def _idea_verdict(by_axis: Dict[str, IdeaQualityAxis], missing_axis: bool) -> str:
    """三轴评分 → 结论：A≤2 或 C≤2 封顶 borderline；齐全且均分≥4 为 strong。"""
    if missing_axis:
        return "unrated"
    if by_axis["A"].score <= 2 or by_axis["C"].score <= 2:
        return "borderline"
    if min(axis.score for axis in by_axis.values()) >= 4:
        return "strong"
    return "normal"


def check_idea_quality(brief: RQBrief, source_text: str) -> IdeaQualityCheck:
    """三轴评分判定：轴齐全、分数合法、证据逐字接地、borderline 封顶。"""
    quality = brief.idea_quality
    if quality is None:
        return IdeaQualityCheck(
            issues=(GateIssue("missing_idea_quality", "缺少选题质量评分"),),
            verdict="unrated",
        )
    issues: List[GateIssue] = []
    scores: List[Tuple[str, int]] = []
    by_axis: Dict[str, IdeaQualityAxis] = {}
    for axis in quality.axes:
        key = _normalize_text(axis.axis).upper()
        by_axis[key] = axis
        scores.append((key, axis.score))
    for key in REQUIRED_AXES:
        if key not in by_axis:
            issues.append(GateIssue("missing_axis", f"缺少评分轴 {key}", False, key))
    for key, axis in by_axis.items():
        if not 1 <= axis.score <= 5:
            issues.append(
                GateIssue("invalid_score", f"轴 {key} 分数越界: {axis.score}", False, key)
            )
        if not axis.evidence:
            issues.append(GateIssue("axis_without_evidence", f"轴 {key} 缺少原文证据", False, key))
        elif not all(_is_grounded(item, source_text) for item in axis.evidence):
            issues.append(
                GateIssue(
                    "evidence_not_grounded",
                    f"轴 {key} 的证据未在原文中逐字命中",
                    False,
                    key,
                )
            )
    missing_axis = any(issue.code == "missing_axis" for issue in issues)
    verdict = _idea_verdict(by_axis, missing_axis=missing_axis)
    return IdeaQualityCheck(issues=tuple(issues), verdict=verdict, scores=tuple(scores))


def build_source_text(
    brief: RQBrief,
    turns: Sequence[IdeationTurn] = (),
    initial_direction: str = "",
) -> str:
    """拼装"原文"：brief 各字段 + 对话内容（+ 初始方向）——证据接地的比对基准。"""
    parts: List[str] = [brief.research_question]
    if initial_direction:
        parts.append(initial_direction)
    parts.extend(brief.hypotheses)
    parts.extend(brief.key_concepts)
    parts.extend(brief.method_hints)
    parts.extend(turn.content for turn in turns)
    return "\n".join(part for part in parts if part)


# ── M2 P1-4：IdeaSpark 式契约检查（全部 advisory，不阻塞）──────────────

_BOTTLENECK_CITE_RE = re.compile(r"\[cite:[A-Za-z0-9_-]+\]")
_BOTTLENECK_MIN_CITATIONS = 2
#: 瓶颈陈述里的「解法」措辞——应只写失败机制不写解法。
_SOLUTION_MARKERS = (
    "我们提出",
    "本文提出",
    "我们设计",
    "我们引入",
    "we propose",
    "we introduce",
    "we present",
)
_DIRECTION_VERDICTS = ("adopted", "departed", "n_a")
#: 方法谱系年龄阈值：祖先节点超过该年龄 → 提示「旧法重提」。
OLD_METHOD_AGE_YEARS = 16


def check_bottleneck(brief: RQBrief) -> Tuple[GateIssue, ...]:
    """瓶颈陈述契约：非空 + ≥2 处 [cite:key] 支撑 + 不写解法（advisory）。"""
    text = _normalize_text(brief.bottleneck_statement)
    if not text:
        return (
            GateIssue(
                "missing_bottleneck",
                "缺少瓶颈陈述：bottleneck_statement 需说明领域失败机制（只写问题不写解法）",
            ),
        )
    issues: List[GateIssue] = []
    citations = set(_BOTTLENECK_CITE_RE.findall(text))
    if len(citations) < _BOTTLENECK_MIN_CITATIONS:
        issues.append(
            GateIssue(
                "bottleneck_needs_citations",
                f"瓶颈陈述需至少引用 {_BOTTLENECK_MIN_CITATIONS} 篇文献支撑（[cite:key]）",
            )
        )
    lowered = text.lower()
    if any(marker in lowered for marker in _SOLUTION_MARKERS):
        issues.append(
            GateIssue(
                "bottleneck_mentions_solution",
                "瓶颈陈述应只描述失败机制，不写解法（去掉「我们提出 / we propose」类措辞）",
            )
        )
    return tuple(issues)


def check_user_direction(brief: RQBrief, source_text: str) -> Tuple[GateIssue, ...]:
    """用户方向契约：verbatim span 接地 + 处置必填 + departed 需理由（advisory）。"""
    issues: List[GateIssue] = []
    direction = _normalize_text(brief.user_direction)
    excluded = _normalize_text(brief.excluded_direction)
    if direction and source_text and not _is_grounded(direction, source_text):
        issues.append(
            GateIssue(
                "direction_not_grounded",
                "user_direction 必须是会话原文的逐字摘录",
            )
        )
    if excluded and source_text and not _is_grounded(excluded, source_text):
        issues.append(
            GateIssue(
                "excluded_direction_not_grounded",
                "excluded_direction 必须是会话原文的逐字摘录",
            )
        )
    if direction:
        disposition = brief.user_direction_disposition
        if disposition is None:
            issues.append(
                GateIssue(
                    "missing_direction_disposition",
                    "存在 user_direction 时须给出 adopted / departed / n_a 处置",
                )
            )
        else:
            verdict = _normalize_text(disposition.verdict).lower()
            if verdict not in _DIRECTION_VERDICTS:
                issues.append(
                    GateIssue(
                        "invalid_direction_disposition",
                        f"user_direction_disposition 非法: {disposition.verdict!r}",
                    )
                )
            elif verdict == "departed" and not _normalize_text(disposition.reason):
                issues.append(
                    GateIssue(
                        "departed_without_reason",
                        "偏离用户方向（departed）必须给出理由",
                    )
                )
    return tuple(issues)


def check_method_lineage(brief: RQBrief) -> Tuple[GateIssue, ...]:
    """方法谱系：祖先节点年龄 >16 年 → 提示「旧法重提」（advisory）。"""
    issues: List[GateIssue] = []
    for node in brief.method_lineage:
        raw_age = getattr(node, "age_years", None)
        try:
            age = int(raw_age) if raw_age is not None else None
        except (TypeError, ValueError):
            age = None
        name = str(getattr(node, "name", "") or "")
        if age is not None and age > OLD_METHOD_AGE_YEARS:
            issues.append(
                GateIssue(
                    "old_method_lineage",
                    f"祖先节点「{name}」年龄 {age} 年（>{OLD_METHOD_AGE_YEARS}）——"
                    "确认不是在重提旧法",
                    False,
                    name,
                )
            )
    return tuple(issues)


def evaluate_brief_quality(brief: RQBrief, source_text: str = "") -> QualityReport:
    """跑完全部门禁，返回总报告。"""
    return QualityReport(
        falsification=check_falsification(brief),
        naive_baseline=check_naive_baseline(brief),
        idea_quality=check_idea_quality(brief, source_text),
        bottleneck=check_bottleneck(brief),
        user_direction=check_user_direction(brief, source_text),
        method_lineage=check_method_lineage(brief),
    )


__all__ = [
    "DIRECTIONS",
    "OLD_METHOD_AGE_YEARS",
    "REQUIRED_AXES",
    "FalsificationCheck",
    "GateIssue",
    "IdeaQualityCheck",
    "QualityReport",
    "build_source_text",
    "check_bottleneck",
    "check_falsification",
    "check_idea_quality",
    "check_method_lineage",
    "check_naive_baseline",
    "check_user_direction",
    "evaluate_brief_quality",
    "falsification_structure_check",
]
