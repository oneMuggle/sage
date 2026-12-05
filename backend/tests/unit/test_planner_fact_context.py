"""planner 拆解 prompt 的 fact_context 区块测试（编排闭环 M12）。"""

from __future__ import annotations

from backend.orchestration.planner import Planner


def _prompt(context):
    planner = Planner.__new__(Planner)  # 绕过 __init__ 的 LLM 装配
    return Planner._build_decomposition_prompt(planner, "实现登录", context=context)


def test_prompt_includes_fact_context_section():
    prompt = _prompt({"fact_context": "- sage.uses = FastAPI"})
    assert "事实账本" in prompt
    assert "sage.uses = FastAPI" in prompt


def test_prompt_without_fact_context_unchanged():
    prompt = _prompt({"clarifications": ["用 Python"]})
    assert "事实账本" not in prompt
