"""事实接地纪律 system prompt（会话 0129a189 复盘 P0-3）。

报告凭记忆写出未核实事实（Chromium 98 / Electron 2022-04）→ system prompt
必须显式要求「版本/日期/数量断言要有本轮证据，否则标注未核实」+ `path:line`
引用格式，并保持既有分层次序（安全规则 → 接地纪律 → 专家身份）。
"""

from __future__ import annotations

from backend.chat.specialist_prompt_composer import (
    compose_system_prompt,
    compose_system_prompt_simple,
)


def test_grounding_block_present_in_composed_prompt():
    prompt = compose_system_prompt()
    assert "## 证据与事实接地" in prompt
    assert "未核实" in prompt
    assert "path:line" in prompt


def test_grounding_block_order_after_safety_rules_before_identity():
    prompt = compose_system_prompt()
    safety_idx = prompt.index("## 安全规则")
    grounding_idx = prompt.index("## 证据与事实接地")
    identity_idx = prompt.index("你是 Sage")
    assert safety_idx < grounding_idx < identity_idx


def test_grounding_block_survives_specialist_profile():
    prompt = compose_system_prompt(
        specialist_profile={"name": "测试专家", "system_prompt": "你是测试专家。"}
    )
    assert "## 证据与事实接地" in prompt
    assert "## 专家身份" in prompt


def test_simple_composer_includes_grounding():
    assert "## 证据与事实接地" in compose_system_prompt_simple()
