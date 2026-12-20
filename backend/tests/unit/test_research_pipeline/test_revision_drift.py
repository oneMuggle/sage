"""修订防漂移（drift.py）测试：强度梯子 / token 守恒 / 处置账本 / 矩阵集成。"""

from __future__ import annotations

from backend.revision_coach.drift import (
    DriftDisposition,
    assess_revision_drift,
    check_token_conservation,
    detect_claim_strength_drift,
    sentence_strength,
    split_sentences,
)
from backend.revision_coach.models import RevisionSession
from backend.revision_coach.rr_matrix import build_rr_matrix


def test_split_sentences_cjk_and_english():
    text = "第一句。第二句！Third sentence. Fourth sentence.\n第五句； 尾随"
    sentences = split_sentences(text)
    assert "第一句。" in sentences
    assert "第二句！" in sentences
    assert "Third sentence." in sentences
    assert "Fourth sentence." in sentences
    assert any(s.startswith("第五句") for s in sentences)


def test_sentence_strength_tiers():
    assert sentence_strength("X is consistent with Y")[0] == 0
    assert sentence_strength("X is associated with Y")[0] == 1
    assert sentence_strength("X predicts Y")[0] == 2
    assert sentence_strength("X contributes to Y")[0] == 3
    assert sentence_strength("X leads to Y")[0] == 4
    assert sentence_strength("X proves Y")[0] == 5
    assert sentence_strength("这是一句普通的话。")[0] == -1


def test_detect_strengthened():
    old = "The intervention is associated with higher recall on benchmark B."
    new = "The intervention proves higher recall on benchmark B."
    findings = detect_claim_strength_drift(old, new)
    assert [f.kind for f in findings] == ["strengthened"]
    assert findings[0].old_strength == 1
    assert findings[0].new_strength == 5


def test_detect_weakened_is_also_drift():
    old = "该方法导致召回率大幅下降。"
    new = "该方法可能与召回率大幅下降相关。"
    findings = detect_claim_strength_drift(old, new)
    assert [f.kind for f in findings] == ["weakened"]
    assert findings[0].new_strength < findings[0].old_strength


def test_detect_hedge_lost():
    old = "The method may improve accuracy on dataset D."
    new = "The method improves accuracy on dataset D."
    findings = detect_claim_strength_drift(old, new)
    assert [f.kind for f in findings] == ["hedge_lost"]


def test_detect_caveat_removed():
    old = "However, the gain is small on natural images."
    new = "The gain is small on natural images."
    findings = detect_claim_strength_drift(old, new)
    assert [f.kind for f in findings] == ["caveat_removed"]


def test_no_drift_on_unchanged_sentence():
    draft = "The method shows stable performance across three seeds."
    assert detect_claim_strength_drift(draft, draft) == []


def test_token_conservation_numbers_and_citations():
    old = "准确率达到 92%，引用 [cite:p1] 与 [cite:p2]。"
    new = "准确率达到 95%，引用 [cite:p1]。"
    result = check_token_conservation(old, new)
    assert result["ok"] is False
    assert result["numbers"]["added"] == ["95%"]
    assert result["numbers"]["removed"] == ["92%"]
    assert result["citations"]["removed"] == ["p2"]
    assert result["citations"]["added"] == []
    same = check_token_conservation(old, old)
    assert same["ok"] is True


def test_assess_revision_drift_status_and_dispositions():
    old = "The treatment is associated with improved accuracy."
    new = "The treatment causes improved accuracy."

    clean = assess_revision_drift(old, old)
    assert clean["status"] == "clean"
    assert clean["findings"] == []

    pending = assess_revision_drift(old, new)
    assert pending["status"] == "pending"
    assert pending["pending_count"] == 1
    finding = pending["findings"][0]

    # pause 不算处置；缺理由的 authorize 也不算
    paused = assess_revision_drift(
        old,
        new,
        [
            DriftDisposition(
                kind=finding["kind"], old_text=finding["old_text"], action="pause"
            )
        ],
    )
    assert paused["status"] == "pending"
    no_reason = assess_revision_drift(
        old,
        new,
        [
            DriftDisposition(
                kind=finding["kind"],
                old_text=finding["old_text"],
                action="authorize_with_reason",
                reason=" ",
            )
        ],
    )
    assert no_reason["status"] == "pending"

    disposed = assess_revision_drift(
        old,
        new,
        [
            DriftDisposition(
                kind=finding["kind"],
                old_text=finding["old_text"],
                action="authorize_with_reason",
                reason="审稿人要求收紧表述",
            )
        ],
    )
    assert disposed["status"] == "disposed"
    assert disposed["pending_count"] == 0
    assert disposed["resolved"][0]["disposition"]["reason"] == "审稿人要求收紧表述"

    restored = assess_revision_drift(
        old,
        new,
        [
            DriftDisposition(
                kind=finding["kind"], old_text=finding["old_text"], action="restore"
            )
        ],
    )
    assert restored["status"] == "disposed"


def test_rr_matrix_includes_drift_when_previous_draft_given():
    session = RevisionSession(
        id="rs1",
        project_id="p1",
        roadmap=("加强论点",),
        rounds=(),
    )
    old = "The treatment is associated with improved accuracy [cite:p1]."
    new = "The treatment causes improved accuracy [cite:p1]."
    matrix = build_rr_matrix(session, draft=new, previous_draft=old)
    assert matrix.drift is not None
    assert matrix.drift["status"] == "pending"
    assert matrix.drift["findings"][0]["kind"] == "strengthened"
    assert matrix.drift["token_conservation"]["ok"] is True
    assert matrix.to_dict()["drift"]["status"] == "pending"

    # 未提供 previous_draft → drift 为 None（行为向后兼容）
    no_prev = build_rr_matrix(session, draft=new)
    assert no_prev.drift is None
    assert no_prev.to_dict()["drift"] is None


def test_detect_plain_to_strength_phrase_transitions():
    strengthened = detect_claim_strength_drift(
        "The method improves accuracy.", "The method proves accuracy."
    )
    assert [f.kind for f in strengthened] == ["strengthened"]
    assert strengthened[0].old_strength == -1
    assert strengthened[0].new_strength == 5

    weakened = detect_claim_strength_drift(
        "The method proves accuracy.", "The method improves accuracy."
    )
    assert [f.kind for f in weakened] == ["weakened"]


def test_month_name_not_treated_as_hedge():
    findings = detect_claim_strength_drift(
        "In May 2024, the method reduces error.",
        "In May 2024, the method lowers error.",
    )
    assert findings == []
    lost = detect_claim_strength_drift(
        "In May 2024, the method may reduce error.",
        "In May 2024, the method reduces error.",
    )
    assert [f.kind for f in lost] == ["hedge_lost"]


def test_chinese_caveat_false_positive_guards():
    # 「不过滤」里的「不过」不算 caveat——只删了「然而」应判 caveat_removed
    findings = detect_claim_strength_drift(
        "本方法不过滤噪声，然而效果更好。", "本方法不过滤噪声，效果更好。"
    )
    assert [f.kind for f in findings] == ["caveat_removed"]


def test_split_sentences_keeps_abbreviations():
    sentences = split_sentences("Smith et al. 2024 showed gains. Next sentence here.")
    assert sentences == ["Smith et al. 2024 showed gains.", "Next sentence here."]


def test_tokens_only_change_makes_status_pending_and_ack_disposes():
    old = "准确率达到 92%。"
    new = "准确率达到 95%。"
    report = assess_revision_drift(old, new)
    assert report["status"] == "pending"
    assert report["token_pending"] is True
    assert report["pending_count"] == 0
    acked = assess_revision_drift(
        old,
        new,
        [
            DriftDisposition(
                kind="token_change",
                old_text="",
                action="authorize_with_reason",
                reason="审稿人更正数据",
            )
        ],
    )
    assert acked["status"] == "disposed"
    assert acked["token_pending"] is False


def test_rr_matrix_endpoint_tolerates_null_drift_fields():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.revision_coach.router import (
        SessionStore,
        create_revision_coach_router,
    )

    store = SessionStore()
    session = RevisionSession(id="rs-null", project_id="p1", roadmap=("x",), rounds=())
    store._sessions["rs-null"] = session  # 预置会话（避免跨 loop 触发 LazyLock）

    async def llm(prompt: str) -> str:
        return "{}"

    app = FastAPI()
    app.include_router(create_revision_coach_router(lambda: llm, store))
    client = TestClient(app)
    resp = client.post(
        "/api/v1/revision-coach/rs-null/rr-matrix",
        json={
            "draft": "d",
            "findings": [],
            "previous_draft": None,
            "drift_dispositions": None,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["drift"] is None
