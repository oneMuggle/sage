"""审稿面板校准（gold set）：对照用户裁决金标测决策误差画像。

对标 ARS ``academic-paper-reviewer/references/calibration_mode_protocol.md``：

- 输入用户裁决的 gold set（每例：稿件 + 期望决策 accept/minor/major/reject）；
- 对每例运行既有审稿面板 + 编辑综合，得到预测决策；
- 决策二值侧：可接受侧 = accept / minor，拒稿侧 = major / reject；
  - **FNR**（过严）= 可接受侧金标被判 major / reject；
  - **FPR**（过宽）= 拒稿侧金标被判 accept / minor；
  - **balanced accuracy** = (sensitivity + specificity) / 2；
  - **exact agreement** = 四标签完全一致数与比例；
  - **Minor/Major 边界 2×2**（两侧金标都出现时才可估计）；
- 验收阈值沿用 ARS：FNR < 0.15 且 FPR < 0.10（严格小于）；缺任一侧 → 指标不可计算（None）；
- **金标隔离**：``run_calibration`` 只把稿件标题 / 正文交给 ``review_fn``，gold 标签
  在面板决策返回后再参与比较，不进入审稿 / 综合提示词；
- 单轮面板（不做重复集成 / 自助区间）；小样本结论不可外推。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Tuple``）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from .models import ReviewDecision
from .synthesizer import DECISION_SEVERITY

#: ARS 双阈值：FNR < 0.15 且 FPR < 0.10。
CALIBRATION_FNR_THRESHOLD = 0.15
CALIBRATION_FPR_THRESHOLD = 0.10
#: gold set 例数范围（上限 20 防一次请求打爆 LLM 预算；ARS full tier 推荐 5-20）。
MIN_CASES = 1
MAX_CASES = 20
#: 重复运行上限（full 协议 3/5 次多数投票）。
MAX_REPLICATES = 5
#: full 协议门槛：≥5 例、双侧金标、replicates ≥3 → profile_measured。
FULL_PROTOCOL_MIN_CASES = 5
FULL_PROTOCOL_MIN_REPLICATES = 3
#: directional 协议门槛：≥3 例。
DIRECTIONAL_MIN_CASES = 3
CALIBRATION_STATUS_NOT_CALIBRATED = "not_calibrated"
CALIBRATION_STATUS_DIRECTIONAL = "directional"
CALIBRATION_STATUS_PROFILE_MEASURED = "profile_measured"
#: bootstrap 样本上限。
MAX_BOOTSTRAP_SAMPLES = 2000
#: 单次校准请求总审稿次数上限（len(cases) × replicates），防 replicates 放大失控。
MAX_CALIBRATION_TOTAL_RUNS = 60

#: 可接受侧 / 拒稿侧决策集合。
ACCEPTABLE_SIDE: Tuple[ReviewDecision, ...] = (
    ReviewDecision.ACCEPT,
    ReviewDecision.MINOR,
)
REJECT_SIDE: Tuple[ReviewDecision, ...] = (
    ReviewDecision.MAJOR,
    ReviewDecision.REJECT,
)

_RATE_DIGITS = 4


@dataclass(frozen=True)
class GoldCase:
    """单条 gold set 案例（``expected`` 只在比较阶段使用，不传给审稿）。"""

    index: int
    paper_title: str
    paper_content: str
    expected: ReviewDecision


def parse_gold_decision(raw: Any) -> ReviewDecision:
    """解析 gold 裁决决策（仅 accept/minor/major/reject）。"""
    text = str(raw or "").strip().lower()
    try:
        return ReviewDecision(text)
    except ValueError as exc:
        legal = "/".join(decision.value for decision in ReviewDecision)
        raise ValueError(
            f"expected_decision 非法: {raw!r}（允许: {legal}）"
        ) from exc


def normalize_gold_cases(raw_cases: Sequence[Any]) -> Tuple[GoldCase, ...]:
    """校验并规范化 gold set 输入；非法输入抛 ValueError。"""
    if not isinstance(raw_cases, (list, tuple)):  # noqa: UP038 — py38 兼容
        raise ValueError("cases 必须是数组")
    if len(raw_cases) < MIN_CASES:
        raise ValueError("cases 不能为空（至少 1 例）")
    if len(raw_cases) > MAX_CASES:
        raise ValueError(f"cases 过多：最多 {MAX_CASES} 例")
    cases: List[GoldCase] = []
    for index, raw in enumerate(raw_cases):
        if not isinstance(raw, dict):
            raise ValueError(f"cases[{index}] 必须是对象")
        content = raw.get("paper_content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError(f"cases[{index}].paper_content 不能为空")
        title = raw.get("paper_title")
        title_text = title.strip() if isinstance(title, str) else ""
        cases.append(
            GoldCase(
                index=index,
                paper_title=title_text,
                paper_content=content.strip(),
                expected=parse_gold_decision(raw.get("expected_decision")),
            )
        )
    return tuple(cases)


def decision_direction(
    expected: ReviewDecision, predicted: ReviewDecision
) -> str:
    """预测相对金标的方向：exact（一致）/ lenient（过宽）/ harsh（过严）。"""
    if predicted == expected:
        return "exact"
    if DECISION_SEVERITY[predicted] < DECISION_SEVERITY[expected]:
        return "lenient"
    return "harsh"


@dataclass(frozen=True)
class DecisionErrorProfile:
    """决策误差画像（对照 gold set 的二值侧指标 + 四标签一致率 + 边界计数）。"""

    n: int
    exact_agreement: int
    exact_agreement_rate: Optional[float]
    acceptable_gold_n: int
    reject_gold_n: int
    sensitivity: Optional[float]
    specificity: Optional[float]
    fnr: Optional[float]
    fpr: Optional[float]
    balanced_accuracy: Optional[float]
    minor_major_boundary: Optional[Dict[str, int]]
    passed: Optional[bool]
    missing_sides: Tuple[str, ...]
    thresholds: Dict[str, float]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "n": self.n,
            "exact_agreement": self.exact_agreement,
            "exact_agreement_rate": self.exact_agreement_rate,
            "acceptable_gold_n": self.acceptable_gold_n,
            "reject_gold_n": self.reject_gold_n,
            "sensitivity": self.sensitivity,
            "specificity": self.specificity,
            "fnr": self.fnr,
            "fpr": self.fpr,
            "balanced_accuracy": self.balanced_accuracy,
            "minor_major_boundary": self.minor_major_boundary,
            "passed": self.passed,
            "missing_sides": list(self.missing_sides),
            "thresholds": dict(self.thresholds),
        }


def _rate(numerator: int, denominator: int) -> Optional[float]:
    if denominator <= 0:
        return None
    return round(numerator / denominator, _RATE_DIGITS)


def compute_decision_error_profile(
    pairs: Sequence[Tuple[ReviewDecision, ReviewDecision]],
) -> DecisionErrorProfile:
    """由 (gold, predicted) 决策对计算误差画像（纯函数，无 LLM）。

    缺任一侧（可接受侧 / 拒稿侧无金标）时对应指标与 ``passed`` 为 None，
    并在 ``missing_sides`` 标出缺失侧；Minor/Major 边界表需要 ``minor`` 与
    ``major`` 金标都出现，否则为 None。
    """
    pair_list = list(pairs)
    n = len(pair_list)
    exact = sum(1 for gold, pred in pair_list if gold == pred)

    acceptable_gold = [
        (gold, pred) for gold, pred in pair_list if gold in ACCEPTABLE_SIDE
    ]
    reject_gold = [(gold, pred) for gold, pred in pair_list if gold in REJECT_SIDE]

    acceptable_n = len(acceptable_gold)
    reject_n = len(reject_gold)
    tp = sum(1 for _, pred in acceptable_gold if pred in ACCEPTABLE_SIDE)
    fn = acceptable_n - tp
    tn = sum(1 for _, pred in reject_gold if pred in REJECT_SIDE)
    fp = reject_n - tn

    # 阈值判定与 balanced accuracy 基于未舍入的原始比率（避免舍入边界误判）。
    raw_sensitivity = tp / acceptable_n if acceptable_n else None
    raw_specificity = tn / reject_n if reject_n else None
    raw_fnr = fn / acceptable_n if acceptable_n else None
    raw_fpr = fp / reject_n if reject_n else None
    sensitivity = (
        round(raw_sensitivity, _RATE_DIGITS) if raw_sensitivity is not None else None
    )
    specificity = (
        round(raw_specificity, _RATE_DIGITS) if raw_specificity is not None else None
    )
    fnr = round(raw_fnr, _RATE_DIGITS) if raw_fnr is not None else None
    fpr = round(raw_fpr, _RATE_DIGITS) if raw_fpr is not None else None
    balanced_accuracy: Optional[float] = None
    if raw_sensitivity is not None and raw_specificity is not None:
        balanced_accuracy = round(
            (raw_sensitivity + raw_specificity) / 2, _RATE_DIGITS
        )

    missing: List[str] = []
    if acceptable_n == 0:
        missing.append("acceptable")
    if reject_n == 0:
        missing.append("reject")

    passed: Optional[bool] = None
    if raw_fnr is not None and raw_fpr is not None:
        passed = (
            raw_fnr < CALIBRATION_FNR_THRESHOLD
            and raw_fpr < CALIBRATION_FPR_THRESHOLD
        )

    minor_gold = [pred for gold, pred in pair_list if gold == ReviewDecision.MINOR]
    major_gold = [pred for gold, pred in pair_list if gold == ReviewDecision.MAJOR]
    boundary: Optional[Dict[str, int]] = None
    if minor_gold and major_gold:
        boundary = {
            "minor_kept": sum(1 for p in minor_gold if p in ACCEPTABLE_SIDE),
            "minor_crossed": sum(1 for p in minor_gold if p in REJECT_SIDE),
            "major_crossed": sum(1 for p in major_gold if p in ACCEPTABLE_SIDE),
            "major_kept": sum(1 for p in major_gold if p in REJECT_SIDE),
        }

    return DecisionErrorProfile(
        n=n,
        exact_agreement=exact,
        exact_agreement_rate=_rate(exact, n),
        acceptable_gold_n=acceptable_n,
        reject_gold_n=reject_n,
        sensitivity=sensitivity,
        specificity=specificity,
        fnr=fnr,
        fpr=fpr,
        balanced_accuracy=balanced_accuracy,
        minor_major_boundary=boundary,
        passed=passed,
        missing_sides=tuple(missing),
        thresholds={
            "fnr": CALIBRATION_FNR_THRESHOLD,
            "fpr": CALIBRATION_FPR_THRESHOLD,
        },
    )


ReviewFn = Callable[[str, str], Awaitable[ReviewDecision]]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()  # noqa: UP017


def _majority_decision(decisions: Sequence[ReviewDecision]) -> ReviewDecision:
    """多次重复审稿的多数投票；平票取更严（severity 数字更大）的一方。"""
    if not decisions:
        raise ValueError("decisions 不能为空")
    counts: Dict[ReviewDecision, int] = {}
    for decision in decisions:
        counts[decision] = counts.get(decision, 0) + 1
    best_count = max(counts.values())
    tied = [decision for decision, count in counts.items() if count == best_count]
    return max(tied, key=lambda decision: DECISION_SEVERITY[decision])


def calibration_status(
    n: int, replicates: int, *, has_both_sides: bool
) -> str:
    """校准协议状态（状态纪律，对标 ARS calibration_status）。

    - ``profile_measured``：n ≥ 5、双侧金标齐备且 replicates ≥ 3（full 协议）；
    - ``directional``：n ≥ 3（仅可作方向性参考）；
    - ``not_calibrated``：其余。
    """
    if (
        n >= FULL_PROTOCOL_MIN_CASES
        and replicates >= FULL_PROTOCOL_MIN_REPLICATES
        and has_both_sides
    ):
        return CALIBRATION_STATUS_PROFILE_MEASURED
    if n >= DIRECTIONAL_MIN_CASES:
        return CALIBRATION_STATUS_DIRECTIONAL
    return CALIBRATION_STATUS_NOT_CALIBRATED


def _raw_rates(
    pairs: Sequence[Tuple[ReviewDecision, ReviewDecision]],
) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    acceptable = [pair for pair in pairs if pair[0] in ACCEPTABLE_SIDE]
    reject = [pair for pair in pairs if pair[0] in REJECT_SIDE]
    fnr = (
        sum(1 for _gold, pred in acceptable if pred in REJECT_SIDE) / len(acceptable)
        if acceptable
        else None
    )
    fpr = (
        sum(1 for _gold, pred in reject if pred in ACCEPTABLE_SIDE) / len(reject)
        if reject
        else None
    )
    balanced = (
        ((1.0 - fnr) + (1.0 - fpr)) / 2 if fnr is not None and fpr is not None else None
    )
    return fnr, fpr, balanced


def _percentile(sorted_values: Sequence[float], q: float) -> Optional[float]:
    if not sorted_values:
        return None
    if len(sorted_values) == 1:
        return sorted_values[0]
    position = (len(sorted_values) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = position - lower
    return sorted_values[lower] * (1 - fraction) + sorted_values[upper] * fraction


def bootstrap_decision_profile_intervals(
    pairs: Sequence[Tuple[ReviewDecision, ReviewDecision]],
    *,
    samples: int = 500,
    seed: int = 7,
    ci_level: float = 0.95,
) -> Dict[str, Any]:
    """对 (gold, predicted) 决策对做 bootstrap 百分位置信区间（确定性 seed）。

    每个重采样样本若缺任一侧（可接受/拒稿金标）则该指标不计入；
    有效样本不足一半时该指标区间为 None（不可估，不硬凑）。
    """
    pair_list = list(pairs)
    samples = max(0, min(int(samples), MAX_BOOTSTRAP_SAMPLES))
    empty: Dict[str, Any] = {
        "samples": samples,
        "ci_level": ci_level,
        "fnr": None,
        "fpr": None,
        "balanced_accuracy": None,
    }
    if samples <= 0 or not pair_list:
        return empty
    rng = random.Random(seed)
    n = len(pair_list)
    fnr_vals: List[float] = []
    fpr_vals: List[float] = []
    ba_vals: List[float] = []
    for _ in range(samples):
        resample = [pair_list[rng.randrange(n)] for _ in range(n)]
        fnr, fpr, balanced = _raw_rates(resample)
        if fnr is not None:
            fnr_vals.append(fnr)
        if fpr is not None:
            fpr_vals.append(fpr)
        if balanced is not None:
            ba_vals.append(balanced)
    alpha = (1 - ci_level) / 2
    minimum = max(1, (samples + 1) // 2)

    def _interval(values: List[float]) -> Optional[List[float]]:
        if len(values) < minimum:
            return None
        ordered = sorted(values)
        low = _percentile(ordered, alpha)
        high = _percentile(ordered, 1 - alpha)
        if low is None or high is None:
            return None
        return [round(low, _RATE_DIGITS), round(high, _RATE_DIGITS)]

    return {
        "samples": samples,
        "ci_level": ci_level,
        "fnr": _interval(fnr_vals),
        "fpr": _interval(fpr_vals),
        "balanced_accuracy": _interval(ba_vals),
    }


async def run_calibration(
    cases: Sequence[GoldCase],
    review_fn: ReviewFn,
    *,
    replicates: int = 1,
    bootstrap_samples: int = 0,
    bootstrap_seed: int = 7,
) -> Dict[str, Any]:
    """逐例运行审稿函数并与 gold 比较。

    ``review_fn(paper_title, paper_content)`` 只收到稿件本身（不接收 gold 标签），
    金标隔离：标签仅在此处比较阶段使用。逐例顺序执行以控制 LLM 负载。
    ``replicates`` > 1 时每例重复审稿并多数投票（平票取更严）；
    ``bootstrap_samples`` > 0 时附带 bootstrap 百分位置信区间。
    """
    replicate_count = max(1, min(int(replicates), MAX_REPLICATES))
    case_results: List[Dict[str, Any]] = []
    pairs: List[Tuple[ReviewDecision, ReviewDecision]] = []
    for case in cases:
        decisions = [
            await review_fn(case.paper_title, case.paper_content)
            for _ in range(replicate_count)
        ]
        predicted = _majority_decision(decisions)
        pairs.append((case.expected, predicted))
        case_results.append(
            {
                "index": case.index,
                "paper_title": case.paper_title,
                "expected": case.expected.value,
                "predicted": predicted.value,
                "direction": decision_direction(case.expected, predicted),
                "replicates": [decision.value for decision in decisions],
                "replicate_agreement": all(
                    decision == decisions[0] for decision in decisions
                ),
            }
        )
    profile = compute_decision_error_profile(pairs)
    has_both_sides = bool(profile.acceptable_gold_n and profile.reject_gold_n)
    status = calibration_status(
        len(cases), replicate_count, has_both_sides=has_both_sides
    )
    agreement_rate: Optional[float] = None
    if replicate_count > 1 and case_results:
        # 单 replicate 无从谈「重复一致率」，保持 None（避免误读为稳定性已验证）
        agreement_rate = round(
            sum(1 for item in case_results if item["replicate_agreement"])
            / len(case_results),
            _RATE_DIGITS,
        )
    intervals = (
        bootstrap_decision_profile_intervals(
            pairs, samples=bootstrap_samples, seed=bootstrap_seed
        )
        if bootstrap_samples > 0
        else None
    )
    return {
        "n": len(cases),
        "cases": case_results,
        "metrics": profile.to_dict(),
        "replicates": replicate_count,
        "calibration_status": status,
        "replicate_agreement_rate": agreement_rate,
        "intervals": intervals,
        "generated_at": _now_iso(),
    }


__all__ = [
    "ACCEPTABLE_SIDE",
    "CALIBRATION_FNR_THRESHOLD",
    "CALIBRATION_FPR_THRESHOLD",
    "CALIBRATION_STATUS_DIRECTIONAL",
    "CALIBRATION_STATUS_NOT_CALIBRATED",
    "CALIBRATION_STATUS_PROFILE_MEASURED",
    "DIRECTIONAL_MIN_CASES",
    "DecisionErrorProfile",
    "FULL_PROTOCOL_MIN_CASES",
    "FULL_PROTOCOL_MIN_REPLICATES",
    "GoldCase",
    "MAX_BOOTSTRAP_SAMPLES",
    "MAX_CASES",
    "MAX_REPLICATES",
    "MIN_CASES",
    "REJECT_SIDE",
    "ReviewFn",
    "bootstrap_decision_profile_intervals",
    "calibration_status",
    "compute_decision_error_profile",
    "decision_direction",
    "normalize_gold_cases",
    "parse_gold_decision",
    "run_calibration",
]
