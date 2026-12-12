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
    assert result["reports"] == 3
    assert result["bound_count"] == 3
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
    # 另两个角色各 2 条已绑定（total=4 ≥ 3），失败角色 0 条；
    # 旧的全量 bound>=3 判据会误判通过，逐报告判据必须为 False
    assert result["bound_count"] == 4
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
