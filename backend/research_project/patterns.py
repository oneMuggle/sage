"""研究模式库配置加载器。

从 patterns.yaml 读取预定义的研究模式，返回冻结的 ResearchPattern 实例。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
<<<<<<< HEAD
from typing import Optional, Tuple
=======
>>>>>>> origin/main

import yaml


@dataclass(frozen=True)
class ResearchPattern:
    """预定义的研究模式（不可变）。"""

    id: str
    name: str
    description: str
<<<<<<< HEAD
    trigger_signals: Tuple[str, ...]
    examples: Tuple[str, ...]


_PATTERNS_CACHE: Optional[Tuple[ResearchPattern, ...]] = None


def load_patterns() -> Tuple[ResearchPattern, ...]:
=======
    trigger_signals: tuple[str, ...]
    examples: tuple[str, ...]


_PATTERNS_CACHE: tuple[ResearchPattern, ...] | None = None


def load_patterns() -> tuple[ResearchPattern, ...]:
>>>>>>> origin/main
    """加载 patterns.yaml 并返回冻结的 ResearchPattern 元组（带缓存）。"""
    global _PATTERNS_CACHE
    if _PATTERNS_CACHE is not None:
        return _PATTERNS_CACHE

    yaml_path = Path(__file__).parent / "patterns.yaml"
    with open(yaml_path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    _PATTERNS_CACHE = tuple(
        ResearchPattern(
            id=p["id"],
            name=p["name"],
            description=p["description"],
            trigger_signals=tuple(p.get("trigger_signals", ())),
            examples=tuple(p.get("examples", ())),
        )
        for p in data["patterns"]
    )
    return _PATTERNS_CACHE
