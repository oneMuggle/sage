"""L3b locator 强制与 Layer 3c 语义降级的单元测试。"""

from __future__ import annotations

import pytest

from backend.literature.pipeline_models import Claim, ClaimVerdict
from backend.literature.support import apply_claim_support, summarize_claim_support

CLAIM_TEXT = "该方法在所有数据集上都显著提升"


def _claim(claim_id: str = "c0001", verdict: str = ClaimVerdict.UNVERIFIED) -> Claim:
    return Claim(
        claim_id=claim_id,
        section="intro",
        text=CLAIM_TEXT,
        citation_keys=("k1",),
        verdict=verdict,
    )


def _locator(quote: str = CLAIM_TEXT, locator: str = "p.5") -> dict:
    return {"evidence_id": "e1", "locator": locator, "quote": quote}


class TestLocatorRequirement:
    def test_supported_without_locator_downgrades_to_weak(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "supported", "rationale": "相关"}],
        )
        assert out[0].verdict == ClaimVerdict.FLAGGED
        assert "[level:weak]" in out[0].notes
        assert "[semantic:unlocatable]" in out[0].notes

    def test_supported_with_empty_locator_list_downgrades(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "supported", "locators": []}],
        )
        assert out[0].verdict == ClaimVerdict.FLAGGED

    def test_supported_with_aligned_locator_keeps_supported(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "rationale": "支撑",
                    "locators": [_locator()],
                }
            ],
        )
        assert out[0].verdict == ClaimVerdict.SUPPORTED
        assert "[level:supported]" in out[0].notes

    def test_locator_without_quote_keeps_supported(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "locators": [{"evidence_id": "e1", "locator": "p.5"}],
                }
            ],
        )
        assert out[0].verdict == ClaimVerdict.SUPPORTED

    def test_locator_position_is_recorded_in_notes(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "locators": [_locator()],
                }
            ],
        )
        assert "e1(p.5)" in out[0].notes


class TestSemanticDowngrade:
    def test_direction_mismatch_downgrades_to_unsupported(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "rationale": "相关",
                    "locators": [_locator(quote="该方法在部分数据集上并不显著提升")],
                }
            ],
        )
        assert out[0].verdict == ClaimVerdict.UNSUPPORTED
        assert "[semantic:direction_mismatch]" in out[0].notes

    def test_unrelated_quote_downgrades_to_flagged(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "locators": [_locator(quote="本文提出了一种新的元分析方法")],
                }
            ],
        )
        assert out[0].verdict == ClaimVerdict.FLAGGED
        assert "[semantic:partial_scope]" in out[0].notes


class TestLocatorValidation:
    def test_non_array_locators_raise(self) -> None:
        with pytest.raises(ValueError, match="locators"):
            apply_claim_support(
                [_claim()],
                [{"claim_id": "c0001", "support": "supported", "locators": "p.5"}],
            )

    def test_non_object_locator_raises(self) -> None:
        with pytest.raises(ValueError, match="locator"):
            apply_claim_support(
                [_claim()],
                [{"claim_id": "c0001", "support": "supported", "locators": ["p.5"]}],
            )

    def test_locator_without_evidence_id_raises(self) -> None:
        with pytest.raises(ValueError, match="evidence_id"):
            apply_claim_support(
                [_claim()],
                [
                    {
                        "claim_id": "c0001",
                        "support": "supported",
                        "locators": [{"locator": "p.5"}],
                    }
                ],
            )


class TestNonSupportedVerdictsUntouched:
    def test_flagged_verdict_is_preserved(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "flagged", "rationale": "存疑"}],
        )
        assert out[0].verdict == ClaimVerdict.FLAGGED
        assert "[semantic:partial_scope]" in out[0].notes

    def test_unsupported_verdict_is_preserved(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "unsupported", "rationale": "无支撑"}],
        )
        assert out[0].verdict == ClaimVerdict.UNSUPPORTED
        assert "[semantic:no_support]" in out[0].notes

    def test_unclear_verdict_is_preserved(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "unclear"}],
        )
        assert out[0].verdict == ClaimVerdict.UNCLEAR

    def test_unresolved_claim_is_not_overwritten(self) -> None:
        out = apply_claim_support(
            [_claim(verdict=ClaimVerdict.UNRESOLVED)],
            [{"claim_id": "c0001", "support": "supported"}],
        )
        assert out[0].verdict == ClaimVerdict.UNRESOLVED


class TestSummary:
    def test_summary_includes_levels(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [{"claim_id": "c0001", "support": "flagged", "rationale": "存疑"}],
        )
        summary = summarize_claim_support(out)
        assert summary["levels"]["weak"] == 1
        assert summary["flagged"] == 1

    def test_summary_counts_supported_level(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "locators": [_locator()],
                }
            ],
        )
        summary = summarize_claim_support(out)
        assert summary["levels"]["supported"] == 1

    def test_summary_counts_contradicted_level(self) -> None:
        out = apply_claim_support(
            [_claim()],
            [
                {
                    "claim_id": "c0001",
                    "support": "supported",
                    "locators": [_locator(quote="该方法在部分数据集上并不显著提升")],
                }
            ],
        )
        summary = summarize_claim_support(out)
        assert summary["levels"]["contradicted"] == 1
