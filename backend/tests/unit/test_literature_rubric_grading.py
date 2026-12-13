"""Task 3：rubric 逻辑维度按三级语义支撑扣分。"""

from __future__ import annotations

from typing import List

import pytest

from backend.literature.pipeline_models import Claim, ClaimVerdict, Outline, OutlineSection
from backend.literature.rubric import _score_logic

pytestmark = pytest.mark.unit


def _outline() -> Outline:
    return Outline(title="t", sections=(OutlineSection(id="s1", title="引言"),))


def _draft() -> str:
    return "引言\n" + "正文内容足够长。" * 100


def _claims(verdict: str, count: int = 1) -> List[Claim]:
    return [
        Claim(
            claim_id=f"c{index}",
            section="intro",
            text="干预显著提升了准确率",
            citation_keys=("k1",),
            verdict=verdict,
        )
        for index in range(1, count + 1)
    ]


class TestWeakClaims:
    def test_weak_claims_produce_issue(self) -> None:
        _, issues = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.FLAGGED))
        assert any("支撑不充分" in issue for issue in issues)

    def test_unclear_claims_produce_issue(self) -> None:
        _, issues = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.UNCLEAR))
        assert any("支撑不充分" in issue for issue in issues)

    def test_weak_claims_deduct_one_point(self) -> None:
        strong, _ = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.SUPPORTED))
        weak, _ = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.FLAGGED))
        assert strong - weak == 1

    def test_unverified_claims_are_not_penalized_as_weak(self) -> None:
        _, issues = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.UNVERIFIED)
        )
        assert not any("支撑不充分" in issue for issue in issues)


class TestContradictedClaims:
    def test_contradicted_claims_are_reported(self) -> None:
        _, issues = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.UNSUPPORTED)
        )
        assert any("方向相反" in issue or "不支持" in issue for issue in issues)

    def test_contradicted_claims_deduct_two_points(self) -> None:
        strong, _ = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.SUPPORTED))
        contradicted, _ = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.UNSUPPORTED)
        )
        assert strong - contradicted == 2

    def test_unresolved_claims_are_reported_separately(self) -> None:
        _, issues = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.UNRESOLVED)
        )
        assert any("无法核验" in issue for issue in issues)


class TestScoreOrdering:
    def test_supported_outscores_contradicted(self) -> None:
        strong, _ = _score_logic(_outline(), _draft(), _claims(ClaimVerdict.SUPPORTED))
        contradicted, _ = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.UNSUPPORTED)
        )
        assert strong > contradicted

    def test_empty_claims_report_empty_ledger(self) -> None:
        _, issues = _score_logic(_outline(), _draft(), [])
        assert any("claims 账本为空" in issue for issue in issues)

    def test_all_supported_claims_reach_max_dimension_score(self) -> None:
        score, issues = _score_logic(
            _outline(), _draft(), _claims(ClaimVerdict.SUPPORTED, count=3)
        )
        assert score == 5
        assert issues == []

    def test_mixed_claims_report_all_issue_kinds(self) -> None:
        claims = _claims(ClaimVerdict.SUPPORTED) + _claims(
            ClaimVerdict.FLAGGED, count=1
        )
        claims.append(
            Claim(
                claim_id="cx",
                section="intro",
                text="干预显著提升了准确率",
                citation_keys=("k1",),
                verdict=ClaimVerdict.UNSUPPORTED,
            )
        )
        _, issues = _score_logic(_outline(), _draft(), claims)
        assert any("方向相反" in issue or "不支持" in issue for issue in issues)
        assert any("支撑不充分" in issue for issue in issues)
