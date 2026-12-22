# ruff: noqa: UP006, UP007, UP035
"""agentic 端到端评测（写作 / 审稿工具循环）。

为 ``SAGE_AGENTIC_WRITING`` / ``SAGE_AGENTIC_REVIEW`` 提供可重复的端到端
评测入口，验证「工具循环 → 事件收口 → 确定性核验」整条契约：

- 写作：``write_section_with_tools``（真实收口 + ``verify_section_citations``）；
  评分 = 有正文 ∧ 引用核验通过 ∧ 字数 > 0。
- 审稿：``run_panel`` → ``agent_reviewer.review_with_tools``（真实收口 +
  证据绑定）；评分 = 3 个审稿人报告 ∧ 未绑定证据数为 0 ∧ **每份报告**
  至少一条已绑定意见（防止「单角色循环失败 → 空报告」被误判为通过）。

双模式：

- ``fake``：确定性假 Agent（done 事件 / 固定审稿文本），不依赖 LLM，供 CI；
- ``real``：``build_llm_client_from_settings()`` 构建客户端；未配置 →
  ``SystemExit(2)`` 并提示配置路径。两段用例在**同一个事件循环**内串行，
  客户端用完即关；真实模式不确定性大，仅作手动门控。

``run_writing_case`` / ``run_review_case`` / ``run_evaluation`` 内部使用
``asyncio.run``，**仅可同步调用**（CLI / 同步测试），不要在已有事件循环中调用。

CLI：``python -m backend.research_pipeline.agentic_eval [--fake] [--json]``；
fake 全过 exit 0，任一用例失败 exit 1。
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import shutil
import sys
import tempfile
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Dict, Optional, Sequence

from backend.peer_review import agent_reviewer
from backend.peer_review.models import ReviewerRole
from backend.peer_review.reviewers import DEFAULT_PANEL_ROLES, run_panel
from backend.research_ideation.models import RQBrief
from backend.research_writing.agent_writer import write_section_with_tools
from backend.research_writing.models import SectionPlan

#: 写作 fake 模式的确定性 done 内容（引用白名单内的 p1）。
DEFAULT_WRITING_CONTENT = (
    "该方法以检索增强为核心 [cite:p1]，"
    "证据接地是降低大模型幻觉的关键机制。"
)

#: 审稿用例的稿件正文；fake 审稿意见的「证据」字段必须逐字取自此处。
DEFAULT_PAPER_CONTENT = (
    "我们提出一种检索增强生成框架，并在三个基准上评估。"
    "结果表明，检索证据能显著降低幻觉率。"
)

#: 审稿 fake 输出（三个角色共用）：一条逐字证据绑定的意见。
DEFAULT_FAKE_REVIEW = (
    "SUMMARY: 方法总体可行，但对照组设置需要加强。\n"
    "[MAJOR] 对照组不足 | 缺少无检索基线 | 增加无检索对照组 | 方法节 | 在三个基准上评估\n"
)


@dataclass(frozen=True)
class _EvalPaper:
    """评测用文献卡片（prompts 需要 title/year/venue，grounding 需要 abstract）。"""

    paper_key: str
    title: str
    year: str
    venue: str
    abstract: str


_EVAL_BRIEF = RQBrief(
    research_question="检索增强生成如何降低幻觉？",
    hypotheses=(),
    key_concepts=("检索增强生成", "幻觉"),
    method_hints=(),
    seed_literature=(),
    user_intent="exploratory",
)

_EVAL_PLAN = SectionPlan(
    id="related_work",
    title="相关工作",
    summary="检索增强生成与证据接地综述",
    source_keys=("p1",),
    order=0,
)

_EVAL_PAPERS = (
    _EvalPaper(
        paper_key="p1",
        title="Retrieval-Augmented Generation for Knowledge-Intensive Tasks",
        year="2024",
        venue="ACL",
        abstract="检索增强生成通过引入外部证据降低大语言模型的幻觉率。",
    ),
)


def _event(state: str, content: str = "", error: Optional[str] = None):
    return SimpleNamespace(
        state=SimpleNamespace(value=state), content=content, error=error
    )


class _FakeAgent:
    """按固定事件序列收口的确定性 Agent（实现 run_loop 异步生成器契约）。"""

    def __init__(self, events: Sequence[Any]) -> None:
        self.events = list(events)

    async def run_loop(self, messages, **kwargs):
        for event in self.events:
            yield event


def _static_factory(content: str) -> Callable[[Any], _FakeAgent]:
    return lambda _registry: _FakeAgent([_event("done", content=content)])


def _events_factory(events: Sequence[Any]) -> Callable[[Any], _FakeAgent]:
    return lambda _registry: _FakeAgent(events)


def _build_llm_client() -> Any:
    """LLM 客户端工厂（模块级以便测试注入；未配置返回 None）。"""
    from backend.orchestration.llm_factory import build_llm_client_from_settings

    return build_llm_client_from_settings()


def _single_shot_llm_call(llm_client: Any) -> Callable[[str], Any]:
    """把 chat 客户端适配为 ``LLMCallable``（审稿单发回落用）。"""

    async def call(prompt: str) -> str:
        response = await llm_client.chat(
            messages=[{"role": "user", "content": prompt}]
        )
        return getattr(response, "content", "") or ""

    return call


async def _no_single_shot(_prompt: str):
    # fake 模式不给单发回落喂确定性文本：循环失效必须体现为失败，而不是被兜底掩盖
    raise RuntimeError("agentic eval 未启用单发回落")


async def _run_writing_case(
    *,
    workspace_path: str,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    fake_events: Optional[Sequence[Any]] = None,
    llm_client: Any = None,
) -> Dict[str, Any]:
    if agent_factory is None and fake_events is not None:
        agent_factory = _events_factory(fake_events)

    draft = await write_section_with_tools(
        _EVAL_BRIEF,
        _EVAL_PLAN,
        papers=_EVAL_PAPERS,
        workspace_path=workspace_path,
        llm_client=llm_client,
        agent_factory=agent_factory,
    )
    if draft is None:
        return {
            "ok": False,
            "word_count": 0,
            "unknown_keys": [],
            "content": "",
            "verification": {},
            "citation_f1": {},
        }

    verification = draft.verification or {}
    unknown_keys = list(verification.get("unknown_keys") or [])
    ok = (
        bool((draft.content or "").strip())
        and bool(verification.get("ok"))
        and draft.word_count > 0
    )
    # P2-2 ②：citation F1（gold = 本节 source_keys；P0 必引 = source_keys 全集）。
    from backend.research_writing.citation_metrics import citation_f1_from_text

    citation_metrics = citation_f1_from_text(
        draft.content or "",
        _EVAL_PLAN.source_keys,
        p0_keys=_EVAL_PLAN.source_keys,
    )
    return {
        "ok": ok,
        "word_count": draft.word_count,
        "unknown_keys": unknown_keys,
        "content": draft.content,
        "verification": verification,
        "citation_f1": citation_metrics,
    }


def run_writing_case(
    *,
    workspace_path: str,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    fake_events: Optional[Sequence[Any]] = None,
    llm_client: Any = None,
) -> Dict[str, Any]:
    """运行写作端到端用例，返回 ``{"ok", "word_count", "unknown_keys", ...}``。

    ``agent_factory`` / ``fake_events`` 都不给时走真实 LLM（未配置 → draft
    为 None → ok False）；``fake_events`` 提供确定性事件序列（fake 模式）。
    内部 ``asyncio.run``，仅可同步调用。
    """
    return asyncio.run(
        _run_writing_case(
            workspace_path=workspace_path,
            agent_factory=agent_factory,
            fake_events=fake_events,
            llm_client=llm_client,
        )
    )


async def _run_review_case(
    *,
    workspace_path: str,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    fake_review_text: Optional[str] = None,
    llm_call: Optional[Callable[[str], Any]] = None,
    llm_client: Any = None,
) -> Dict[str, Any]:
    if agent_factory is None:
        text = (
            fake_review_text
            if fake_review_text is not None
            else DEFAULT_FAKE_REVIEW
        )
        agent_factory = _static_factory(text)

    single_shot = llm_call or _no_single_shot

    def raw_call_factory(role: ReviewerRole):
        async def call(prompt: str) -> Optional[str]:
            return await agent_reviewer.review_with_tools(
                role,
                prompt,
                workspace_path=workspace_path,
                llm_client=llm_client,
                agent_factory=agent_factory,
            )

        return call

    reports = await run_panel(
        DEFAULT_PAPER_CONTENT,
        single_shot,
        raw_call_factory=raw_call_factory,
    )
    unbound = sum(report.unbound_count for report in reports)
    bound = sum(report.bound_count for report in reports)
    # 每份报告都必须有已绑定意见：单角色循环/回落失败产生的空报告
    # （unbound 同为 0）不得靠其他报告“凑数”通过
    per_report_bound = all(report.bound_count >= 1 for report in reports)
    ok = len(reports) == len(DEFAULT_PANEL_ROLES) and unbound == 0 and per_report_bound
    return {
        "ok": ok,
        "reports": len(reports),
        "unbound_count": unbound,
        "bound_count": bound,
        "report_details": [report.to_dict() for report in reports],
    }


def run_review_case(
    *,
    workspace_path: str,
    agent_factory: Optional[Callable[[Any], Any]] = None,
    fake_review_text: Optional[str] = None,
    llm_call: Optional[Callable[[str], Any]] = None,
    llm_client: Any = None,
) -> Dict[str, Any]:
    """运行审稿端到端用例，返回 ``{"ok", "reports", "unbound_count", ...}``。

    默认（``agent_factory`` 与 ``fake_review_text`` 都缺省）为确定性 fake；
    real 模式由调用方传入 ``llm_client``（工具循环 + 单发回落共用同一客户端）。
    内部 ``asyncio.run``，仅可同步调用。
    """
    return asyncio.run(
        _run_review_case(
            workspace_path=workspace_path,
            agent_factory=agent_factory,
            fake_review_text=fake_review_text,
            llm_call=llm_call,
            llm_client=llm_client,
        )
    )


async def _run_evaluation_async(*, fake: bool, workspace: str) -> Dict[str, Any]:
    if fake:
        writing = await _run_writing_case(
            workspace_path=workspace,
            fake_events=[_event("done", content=DEFAULT_WRITING_CONTENT)],
        )
        review = await _run_review_case(workspace_path=workspace)
    else:
        client = _build_llm_client()
        if client is None:
            print(  # noqa: T201 — CLI 提示
                "未配置 LLM 端点：请在设置页配置 chat 模型后重试（exit 2）",
                file=sys.stderr,
            )
            raise SystemExit(2)
        try:
            # 两段用例共用同一事件循环与客户端（跨 asyncio.run 复用
            # httpx 连接池会命中「Event loop is closed」）
            writing = await _run_writing_case(
                workspace_path=workspace, llm_client=client
            )
            review = await _run_review_case(
                workspace_path=workspace,
                llm_client=client,
                llm_call=_single_shot_llm_call(client),
            )
        finally:
            close = getattr(client, "close", None)
            if close is not None:
                with contextlib.suppress(Exception):  # 关闭失败不影响评测结论
                    await close()
    return {
        "mode": "fake" if fake else "real",
        "passed": bool(writing.get("ok")) and bool(review.get("ok")),
        "writing": writing,
        "review": review,
    }


def run_evaluation(
    *, fake: bool, workspace_path: Optional[str] = None
) -> Dict[str, Any]:
    """运行完整评测（写作 + 审稿）；real 模式未配置 LLM 时抛 ``SystemExit(2)``。

    未显式传入 ``workspace_path`` 时用临时目录，结束后自动清理。
    """
    created = workspace_path is None
    workspace = workspace_path or tempfile.mkdtemp(prefix="sage-agentic-eval-")
    try:
        return asyncio.run(_run_evaluation_async(fake=fake, workspace=workspace))
    finally:
        if created:
            shutil.rmtree(workspace, ignore_errors=True)


def _format_report(report: Dict[str, Any]) -> str:
    lines = [f"科研 agentic 端到端评测（mode={report['mode']}）", "=" * 40]
    for name in ("writing", "review"):
        case = report.get(name) or {}
        status = "PASS" if case.get("ok") else "FAIL"
        if name == "writing":
            f1 = (case.get("citation_f1") or {}).get("f1")
            detail = (
                f"word_count={case.get('word_count')} "
                f"unknown={case.get('unknown_keys')} f1={f1}"
            )
        else:
            detail = (
                f"reports={case.get('reports')} "
                f"bound={case.get('bound_count')} unbound={case.get('unbound_count')}"
            )
        lines.append(f"  {name:<8} {status}  {detail}")
    lines.append(f"总计: {'PASS' if report['passed'] else 'FAIL'}")
    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="写作/审稿工具循环端到端评测")
    parser.add_argument(
        "--fake",
        action="store_true",
        help="确定性 fake 模式（不依赖 LLM，供 CI 冒烟）",
    )
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON 报告")
    args = parser.parse_args(argv)

    report = run_evaluation(fake=args.fake)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))  # noqa: T201 — CLI 输出
    else:
        print(_format_report(report))  # noqa: T201 — CLI 输出
    return 0 if report["passed"] else 1


__all__ = [
    "DEFAULT_FAKE_REVIEW",
    "DEFAULT_PAPER_CONTENT",
    "DEFAULT_WRITING_CONTENT",
    "main",
    "run_evaluation",
    "run_review_case",
    "run_writing_case",
]


if __name__ == "__main__":
    raise SystemExit(main())
