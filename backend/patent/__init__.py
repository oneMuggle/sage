# ruff: noqa: UP006, UP007, UP035, UP045
"""专利线（P2-7 扩展，对标 patent-disclosure-skill）。

精简移植：子技能路由（含「须点名」门控）、查新两轮召回 + D1 三态门禁、
交底书结构自检、权利要求对照表、修订对话记录。全部确定性纯函数，
不含 LLM / 网络 / 爬虫；完整流程由 shipped skill ``patent-disclosure``
引导 agent 完成，本包是其确定性底座。
"""
from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
