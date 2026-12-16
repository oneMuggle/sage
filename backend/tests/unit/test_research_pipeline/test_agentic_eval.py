# ruff: noqa: UP006, UP007, UP035, UP045
"""agentic_eval 测试：fake 契约 / 评分失败 / 无 LLM 退出码。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.research_pipeline import agentic_eval


def _event(state, content=None, error=None):
    return SimpleNamespace(
        state=SimpleNamespace(value=state), content=content, error=error
    )


class _FakeAgent:
    def __init__(self, events):
        self.events = events

    async def run_loop(self, messages, **kwargs):
        for event in self.events:
            yield event


def _factory(content):
    return lambda _registry: _FakeAgent([_event("done", content=content)])


def test_fake_writing_case_passes(tmp_path):
    result = agentic_eval.run_writing_case(
        workspace_path=str(tmp_path),
        agent_factory=_factory("方法正文 [cite:p1]。"),
    )
    assert result["ok"] is True
    assert result["word_count"] > 0


def test_writing_case_with_failed_event_fails(tmp_path):
    result = agentic_eval.run_writing_case(
        workspace_path=str(tmp_path),
        fake_events=[_event("failed", error="boom")],
    )
    assert result["ok"] is False
    assert result["word_count"] == 0


def test_writing_case_with_unknown_citation_fails(tmp_path):
    result = agentic_eval.run_writing_case(
        workspace_path=str(tmp_path),
        agent_factory=_factory("正文 [cite:ghost]。"),
    )
    assert result["ok"] is False
    assert "ghost" in result["unknown_keys"]


def test_fake_review_case_passes(tmp_path):
    result = agentic_eval.run_review_case(workspace_path=str(tmp_path))
    assert result["ok"] is True
    assert result["reports"] == 4
    assert result["bound_count"] == 4
    assert result["unbound_count"] == 0


def test_review_case_with_unbound_evidence_fails(tmp_path):
    fake_text = "SUMMARY: ok\n[MAJOR] t | d | s | pos | 稿件中不存在的证据\n"
    result = agentic_eval.run_review_case(
        workspace_path=str(tmp_path),
        fake_review_text=fake_text,
    )
    assert result["ok"] is False
    assert result["unbound_count"] > 0


def test_review_case_with_unparseable_output_fails(tmp_path):
    result = agentic_eval.run_review_case(
        workspace_path=str(tmp_path),
        fake_review_text="我读了文件，没有发现问题。",
    )
    assert result["ok"] is False
    assert result["bound_count"] == 0


def test_review_case_with_single_role_failure_fails(tmp_path):
    """单个审稿人循环失败（空报告）不得靠其他报告的绑定数“凑数”通过。"""
    good_text = (
        "SUMMARY: 方法总体可行，但对照组设置需要加强。\n"
        "[MAJOR] 对照组不足 | 缺少无检索基线 | 增加无检索对照组 | 方法节 | 在三个基准上评估\n"
        "[MINOR] 表述含糊 | 基准描述不具体 | 补充数据集名称 | 评估节 | 显著降低幻觉率\n"
    )

    class _RoleAwareAgent:
        async def run_loop(self, messages, **kwargs):
            prompt = messages[-1]["content"]
            if "对抗性审稿人" in prompt:  # devils_advocate 循环失败
                yield _event("failed", error="boom")
                return
            yield _event("done", content=good_text)

    result = agentic_eval.run_review_case(
        workspace_path=str(tmp_path),
        agent_factory=lambda _registry: _RoleAwareAgent(),
    )
    # 另三个角色各 2 条已绑定（total=6 ≥ 3），失败角色 0 条；
    # 旧的全量 bound>=3 判据会误判通过，逐报告判据必须为 False
    assert result["bound_count"] == 6
    assert result["unbound_count"] == 0
    assert result["ok"] is False


def test_cli_fake_mode_passes(capsys):
    code = agentic_eval.main(["--fake", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["passed"] is True


def test_real_mode_without_llm_exits_2(monkeypatch):
    monkeypatch.setattr(agentic_eval, "_build_llm_client", lambda: None)
    with pytest.raises(SystemExit) as exc:
        agentic_eval.main(["--json"])
    assert exc.value.code == 2


def test_build_llm_client_delegates_to_factory(monkeypatch):
    from backend.orchestration import llm_factory

    sentinel = object()
    monkeypatch.setattr(
        llm_factory, "build_llm_client_from_settings", lambda: sentinel
    )
    assert agentic_eval._build_llm_client() is sentinel


def test_single_shot_llm_call_adapter():
    import asyncio

    calls = []

    class _Client:
        async def chat(self, messages):
            calls.append(messages)
            return SimpleNamespace(content="审查意见")

    call = agentic_eval._single_shot_llm_call(_Client())
    assert asyncio.run(call("请审查")) == "审查意见"
    assert calls == [[{"role": "user", "content": "请审查"}]]


def test_single_shot_llm_call_tolerates_missing_content():
    import asyncio

    class _Client:
        async def chat(self, messages):
            return SimpleNamespace(content=None)

    call = agentic_eval._single_shot_llm_call(_Client())
    assert asyncio.run(call("请审查")) == ""


def _stub_real_cases(monkeypatch):
    async def _writing(**kwargs):
        assert kwargs.get("llm_client") is not None
        return {"ok": True, "word_count": 12}

    async def _review(**kwargs):
        assert kwargs.get("llm_client") is not None
        assert callable(kwargs.get("llm_call"))
        return {
            "ok": True,
            "reports": 3,
            "bound_count": 3,
            "unbound_count": 0,
        }

    monkeypatch.setattr(agentic_eval, "_run_writing_case", _writing)
    monkeypatch.setattr(agentic_eval, "_run_review_case", _review)


def test_real_mode_reuses_one_client_and_closes(monkeypatch, tmp_path):
    closed = []

    class _Client:
        async def chat(self, messages):
            return SimpleNamespace(content="")

        async def close(self):
            closed.append(True)

    monkeypatch.setattr(agentic_eval, "_build_llm_client", lambda: _Client())
    _stub_real_cases(monkeypatch)

    report = agentic_eval.run_evaluation(fake=False, workspace_path=str(tmp_path))
    assert report["mode"] == "real"
    assert report["passed"] is True
    assert closed == [True]


def test_real_mode_close_failure_is_suppressed(monkeypatch, tmp_path):
    class _Client:
        async def chat(self, messages):
            return SimpleNamespace(content="")

        async def close(self):
            raise RuntimeError("close boom")

    monkeypatch.setattr(agentic_eval, "_build_llm_client", lambda: _Client())
    _stub_real_cases(monkeypatch)

    report = agentic_eval.run_evaluation(fake=False, workspace_path=str(tmp_path))
    assert report["passed"] is True


def test_format_report_lists_case_details():
    text = agentic_eval._format_report(
        {
            "mode": "fake",
            "passed": False,
            "writing": {"ok": True, "word_count": 3, "unknown_keys": []},
            "review": {
                "ok": False,
                "reports": 3,
                "bound_count": 1,
                "unbound_count": 2,
            },
        }
    )
    assert "科研 agentic 端到端评测（mode=fake）" in text
    assert "writing  PASS  word_count=3" in text
    assert "review   FAIL  reports=3 bound=1 unbound=2" in text
    assert "总计: FAIL" in text


def test_cli_fake_mode_prints_text_report(capsys):
    code = agentic_eval.main(["--fake"])
    assert code == 0
    out = capsys.readouterr().out
    assert "科研 agentic 端到端评测（mode=fake）" in out
    assert "总计: PASS" in out
