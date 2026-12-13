"""论文写作模板加载器：YAML → :class:`PaperTemplate`，严格 schema 校验 + 进程内缓存。

模板文件位于 ``backend/research_writing/templates/*.yaml``。PyInstaller 打包时
必须通过 ``scripts/backend.spec`` 的 ``datas`` 显式打入（PyInstaller 不跟踪静态资源）。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from backend.literature.pipeline_models import validate_section_id
from backend.research_writing.models import PaperTemplate, SectionTemplate

log = logging.getLogger(__name__)

#: 模板目录（frozen 兼容写法，与 backend/services/specialist_templates.py 一致）。
_TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

#: 模板 id 合法字符集（小写字母/数字/下划线/连字符，首字符字母或数字）。
_TEMPLATE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")

_TEMPLATE_FIELDS = frozenset({"id", "name", "description", "sections"})
_SECTION_FIELDS = frozenset(
    {
        "id",
        "title",
        "order",
        "guidance",
        "target_words",
        "requires_citations",
        "min_sources",
    }
)
_TARGET_WORDS_FIELDS = frozenset({"min", "max"})

#: 进程内模板缓存（None 表示尚未加载）。
_cache: Optional[Dict[str, PaperTemplate]] = None


def _check_fields(raw: Dict[str, Any], expected: frozenset, where: str) -> None:
    keys = set(raw.keys())
    missing = expected - keys
    unknown = keys - expected
    if missing:
        raise ValueError(f"{where} 缺少字段: {sorted(missing)}")
    if unknown:
        raise ValueError(f"{where} 含未知字段: {sorted(unknown)}")


def _require_non_empty_str(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} 必须是非空字符串")
    return value.strip()


def _parse_target_words(raw: Any, where: str) -> tuple:
    if not isinstance(raw, dict):
        raise ValueError(f"{where}.target_words 必须是对象")
    _check_fields(raw, _TARGET_WORDS_FIELDS, f"{where}.target_words")
    low = raw["min"]
    high = raw["max"]
    if not isinstance(low, int) or isinstance(low, bool):
        raise ValueError(f"{where}.target_words.min 必须是整数")
    if not isinstance(high, int) or isinstance(high, bool):
        raise ValueError(f"{where}.target_words.max 必须是整数")
    if low < 0:
        raise ValueError(f"{where}.target_words.min 不能为负")
    if high < low:
        raise ValueError(f"{where}.target_words.max 不能小于 min")
    return low, high


def _parse_section(raw: Any, where: str) -> SectionTemplate:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} 必须是对象")
    _check_fields(raw, _SECTION_FIELDS, where)

    section_id = raw["id"]
    if not isinstance(section_id, str) or not validate_section_id(section_id):
        raise ValueError(f"{where}.id 只能含 [A-Za-z0-9_-]: {section_id!r}")

    order = raw["order"]
    if not isinstance(order, int) or isinstance(order, bool):
        raise ValueError(f"{where}.order 必须是整数")

    requires_citations = raw["requires_citations"]
    if not isinstance(requires_citations, bool):
        raise ValueError(f"{where}.requires_citations 必须是布尔值")

    min_sources = raw["min_sources"]
    if not isinstance(min_sources, int) or isinstance(min_sources, bool):
        raise ValueError(f"{where}.min_sources 必须是整数")
    if min_sources < 0:
        raise ValueError(f"{where}.min_sources 不能为负")

    guidance = raw["guidance"]
    if not isinstance(guidance, str):
        raise ValueError(f"{where}.guidance 必须是字符串")

    low, high = _parse_target_words(raw["target_words"], where)

    return SectionTemplate(
        id=section_id,
        title=_require_non_empty_str(raw["title"], f"{where}.title"),
        order=order,
        guidance=guidance.strip(),
        target_words_min=low,
        target_words_max=high,
        requires_citations=requires_citations,
        min_sources=min_sources,
    )


def _parse_template(raw: Any, where: str) -> PaperTemplate:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} 必须是对象")
    _check_fields(raw, _TEMPLATE_FIELDS, where)

    template_id = raw["id"]
    if not isinstance(template_id, str) or not _TEMPLATE_ID_RE.match(template_id):
        raise ValueError(f"{where}.id 非法（应形如 imrad）: {template_id!r}")

    sections_raw = raw["sections"]
    if not isinstance(sections_raw, list) or not sections_raw:
        raise ValueError(f"{where}.sections 必须是非空数组")

    sections = [
        _parse_section(item, f"{where} 第 {index + 1} 节")
        for index, item in enumerate(sections_raw)
    ]

    seen_ids = set()
    for section in sections:
        if section.id in seen_ids:
            raise ValueError(f"{where} 节 id 重复: {section.id}")
        seen_ids.add(section.id)

    orders = sorted(section.order for section in sections)
    if orders != list(range(len(sections))):
        raise ValueError(f"{where}.sections.order 必须从 0 起连续: {orders}")

    return PaperTemplate(
        id=template_id,
        name=_require_non_empty_str(raw["name"], f"{where}.name"),
        description=_require_non_empty_str(raw["description"], f"{where}.description"),
        sections=tuple(sorted(sections, key=lambda s: s.order)),
    )


def _load_template_file(path: Path) -> PaperTemplate:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"模板 {path.name} YAML 解析失败: {exc}") from exc
    return _parse_template(raw, f"模板 {path.name}")


def load_templates() -> Dict[str, PaperTemplate]:
    """加载并缓存全部模板；任一文件非法即抛 ``ValueError``（启动即失败）。"""
    global _cache
    if _cache is not None:
        return _cache

    paths = sorted(_TEMPLATES_DIR.glob("*.yaml"))
    if not paths:
        raise ValueError(f"未找到任何写作模板: {_TEMPLATES_DIR}")

    templates: Dict[str, PaperTemplate] = {}
    for path in paths:
        template = _load_template_file(path)
        if template.id in templates:
            raise ValueError(f"模板 id 重复: {template.id}")
        templates[template.id] = template

    _cache = templates
    log.debug("已加载 %d 个写作模板: %s", len(templates), sorted(templates))
    return _cache


def list_templates() -> List[PaperTemplate]:
    """按 id 排序返回全部模板（供 ``GET /templates`` 使用）。"""
    templates = load_templates()
    return [templates[key] for key in sorted(templates)]


def get_template(template_id: str) -> PaperTemplate:
    templates = load_templates()
    if template_id not in templates:
        raise ValueError(f"未知写作模板: {template_id!r}")
    return templates[template_id]


def reset_template_cache() -> None:
    """清空缓存（仅测试使用）。"""
    global _cache
    _cache = None
