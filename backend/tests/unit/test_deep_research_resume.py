"""deep_research 阶段跳过 + 检查点回调单测（P2-5，2026-12-12）。"""
import importlib
import json
from pathlib import Path

import pytest

# 包里 re-export 了同名函数，直接 `import backend.wiki.deep_research as dr`
# 会绑定到函数而非模块 —— 显式取子模块以 monkeypatch 模块属性。
dr = importlib.import_module("backend.wiki.deep_research")
from backend.wiki.deep_research import ResearchTask, deep_research
from backend.wiki.web_search import SearchProvider, WebSearchResult


class _FakeLLM:
    """检索词生成返回 JSON 数组；综合调用返回正文（记录调用次数）。"""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, messages, temperature: float = 0.0) -> str:
        self.calls += 1
        last = messages[-1]["content"] if messages else ""
        if "搜索查询" in last:
            return json.dumps(["q1", "q2"])
        return "# 综合报告"


def _result(url: str = "https://a.example") -> WebSearchResult:
    return WebSearchResult(title="T", url=url, snippet="s", score=0.9)


@pytest.mark.asyncio()
async def test_full_run_calls_all_phases_and_checkpoints(monkeypatch):
    calls = {"search": 0}

    async def fake_search(**kwargs):
        calls["search"] += 1
        return [_result()]

    monkeypatch.setattr(dr, "multi_query_search", fake_search)
    llm = _FakeLLM()
    checkpoints = []

    async def on_checkpoint(task):
        checkpoints.append(
            (len(task.queries), len(task.web_results), bool(task.synthesis))
        )

    task = ResearchTask(id="j1", topic="主题")
    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=False,
        on_checkpoint=on_checkpoint,
    )

    assert result.status == "done"
    assert result.synthesis == "# 综合报告"
    assert calls["search"] == 1
    # 每阶段完成各一次：检索词 → 搜索结果 → 综合
    assert checkpoints == [(2, 0, False), (2, 1, False), (2, 1, True)]


@pytest.mark.asyncio()
async def test_resume_skips_completed_phases(monkeypatch):
    async def boom_search(**kwargs):  # 已有搜索结果 → 不应再搜索
        raise AssertionError("multi_query_search should be skipped on resume")

    monkeypatch.setattr(dr, "multi_query_search", boom_search)
    llm = _FakeLLM()
    checkpoints = []

    async def on_checkpoint(task):
        checkpoints.append(True)

    task = ResearchTask(id="j2", topic="主题")
    task.queries = ["q1", "q2"]
    task.web_results = [_result()]

    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=False,
        on_checkpoint=on_checkpoint,
    )

    assert result.status == "done"
    assert llm.calls == 1  # 只做综合（检索词生成被跳过）
    assert checkpoints == [True]  # 只有综合阶段产生检查点


@pytest.mark.asyncio()
async def test_resume_with_synthesis_skips_all_llm(monkeypatch):
    async def boom_search(**kwargs):
        raise AssertionError("search must be skipped")

    monkeypatch.setattr(dr, "multi_query_search", boom_search)
    llm = _FakeLLM()

    task = ResearchTask(id="j3", topic="主题")
    task.queries = ["q1"]
    task.web_results = [_result()]
    task.synthesis = "# 已完成的综合"

    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=False,
    )

    assert result.status == "done"
    assert llm.calls == 0
    assert result.synthesis == "# 已完成的综合"


@pytest.mark.asyncio()
async def test_checkpoint_failure_does_not_break_research(monkeypatch):
    async def fake_search(**kwargs):
        return [_result()]

    monkeypatch.setattr(dr, "multi_query_search", fake_search)
    llm = _FakeLLM()

    async def bad_checkpoint(task):
        raise RuntimeError("checkpoint down")

    task = ResearchTask(id="j4", topic="主题")
    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=False,
        on_checkpoint=bad_checkpoint,
    )

    assert result.status == "done"
    assert result.synthesis == "# 综合报告"


@pytest.mark.asyncio()
async def test_empty_search_results_still_error(monkeypatch):
    async def empty_search(**kwargs):
        return []

    monkeypatch.setattr(dr, "multi_query_search", empty_search)
    llm = _FakeLLM()

    task = ResearchTask(id="j5", topic="主题")
    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=False,
    )

    assert result.status == "error"
    assert result.error is not None


@pytest.mark.asyncio()
async def test_resume_skips_ingest_when_saved_path_present(monkeypatch):
    """断点已含 saved_path → 不重复 ingest（防重复 wiki 页）。"""

    async def boom_ingest(**kwargs):
        raise AssertionError("ingest_source must be skipped on resume")

    async def boom_http(*args, **kwargs):
        raise AssertionError("http_post must not be called on resume")

    monkeypatch.setattr(dr, "ingest_source", boom_ingest)
    llm = _FakeLLM()

    task = ResearchTask(id="j6", topic="主题")
    task.queries = ["q1"]
    task.web_results = [_result()]
    task.synthesis = "# 已完成的综合"
    task.saved_path = "wiki/pages/research.md"

    result = await deep_research(
        task=task,
        project_root=Path("/tmp"),
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=True,
        ingest_config=object(),
        http_post=boom_http,
    )

    assert result.status == "done"
    assert result.saved_path == "wiki/pages/research.md"
    assert llm.calls == 0


@pytest.mark.asyncio()
async def test_ingest_success_writes_checkpoint(monkeypatch, tmp_path):
    """ingest 成功赋 saved_path 后必须落检查点（崩溃续跑不重复 ingest）。"""
    from types import SimpleNamespace

    async def fake_search(**kwargs):
        return [_result()]

    async def fake_ingest(**kwargs):
        return SimpleNamespace(wiki_page_path="wiki/pages/r.md")

    async def fake_http(*args, **kwargs):
        return None

    monkeypatch.setattr(dr, "multi_query_search", fake_search)
    monkeypatch.setattr(dr, "ingest_source", fake_ingest)
    llm = _FakeLLM()
    checkpoints = []

    async def on_checkpoint(task):
        checkpoints.append(bool(task.saved_path))

    task = ResearchTask(id="j7", topic="主题")
    result = await deep_research(
        task=task,
        project_root=tmp_path,
        search_provider=SearchProvider.TAVILY,
        llm_call=llm,
        auto_ingest=True,
        ingest_config=object(),
        http_post=fake_http,
        on_checkpoint=on_checkpoint,
    )

    assert result.status == "done"
    assert result.saved_path == "wiki/pages/r.md"
    # 检索词 / 搜索结果 / 综合 / ingest 四次检查点，最后一次已含 saved_path
    assert len(checkpoints) == 4
    assert checkpoints[-1] is True
