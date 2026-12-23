# ruff: noqa: UP006, UP007, UP035, UP045
"""专利子技能路由（对标 patent-disclosure-skill 根 ``SKILL.md`` 路由判定表）。

12 条能力路由 + **「须点名」门控**：对照表 / 专利地图 / 审查答复 / 申请文件 /
案卷 / 专利蒸馏 / 政策简报 / 分案 / 专利围栏（布局）只有用户明确点名才进入
（``explicit=True``）；交底 / 检索 / 解读为开放路由。「查新」就近归交底包，
**不进入检索包**。未命中返回 ``skill=None``。

纯函数，无 LLM / 无网络。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional``）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, Tuple

#: 公开号形态（CN + 6 位以上数字 + 大写字母 + 可选序号），用于「读专利」识别。
PUB_NUMBER_RE = re.compile(r"cn\s*\d{6,}\s*[a-z]\d?")

#: 子技能元数据：id → {name, requires_explicit, gate, summary}。
PATENT_SUBSKILLS: Dict[str, Dict[str, Any]] = {
    "disclosure": {
        "name": "交底（专利点挖掘 + 查新 + 交底书）",
        "requires_explicit": False,
        "gate": "无",
        "summary": "挖专利点 → 查新两轮召回 → D1 三态门禁 → 成稿（发明/实用新型/外观，默认发明）",
    },
    "fence": {
        "name": "保护型 1+N 专利布局（围栏）",
        "requires_explicit": True,
        "gate": "首篇交底已定稿（用户点名可强开）；须分解 → 突围 → 矩阵 → 立项说明后再分件",
        "summary": "首篇定稿后做保护型布局：decompose / design-around / matrix / plan",
    },
    "divisional": {
        "name": "发明分案",
        "requires_explicit": True,
        "gate": "先列材料缺口；分案四件套须同案交底目录并先核验原始申请",
        "summary": "母案与分案规划、原始披露核对",
    },
    "application": {
        "name": "申请文件四件套",
        "requires_explicit": True,
        "gate": "须指定交底目录；缺 schema / 交底书则停下先补交底",
        "summary": "已有交底 → 权利要求 / 说明书 / 摘要 / 附图",
    },
    "docket": {
        "name": "案卷（交底+申请一条龙）",
        "requires_explicit": True,
        "gate": "缺事实问人、不编造；清单缺口最多来回三轮",
        "summary": "按发明人材料一趟写出交底书和申请文件",
    },
    "distill": {
        "name": "专利蒸馏（文风 / 权要思路）",
        "requires_explicit": True,
        "gate": "须有本地交底 / 申请文件 / 公开全文；只有公开号则停下",
        "summary": "申请文件合并成文风；思路按案件从交底与权要对照抽出",
    },
    "search": {
        "name": "著录检索",
        "requires_explicit": False,
        "gate": "无（结果不写成交底查新）",
        "summary": "按发明人/申请人/分类号/名称/摘要等字段检索公布公告；海外检索须点名",
    },
    "reader": {
        "name": "专利解读",
        "requires_explicit": False,
        "gate": "无（不自动进对照表；海外号不顺带做海外检索）",
        "summary": "公开号 / PDF / 全文 → 通俗笔记 + 稳定特征行（claim_features）",
    },
    "chart": {
        "name": "权利要求对照表",
        "requires_explicit": True,
        "gate": "左列须有公开号 / PDF / 权要 / 特征清单；缺特征清单先派解读",
        "summary": "独权特征 vs 对比文件 / 产品 / 标准，逐格证据与强弱（底稿，不出法律意见）",
    },
    "map": {
        "name": "专利地图",
        "requires_explicit": True,
        "gate": "需已有解读入库的案例",
        "summary": "已解读案例摊成五种图（语义地形）",
    },
    "oa": {
        "name": "审查意见答复辅助",
        "requires_explicit": True,
        "gate": "库薄时先引导案例入库；有对比文件的实体缺陷走驳回映射对照",
        "summary": "审查意见问答与内部草稿（用户确认后才出陈述；不替代代理签字）",
    },
    "exam_policy": {
        "name": "审查政策简报",
        "requires_explicit": True,
        "gate": "无（无点名不改技能文件）",
        "summary": "对照国知局口径，说明对交底写法 / 本稿的影响",
    },
}

#: 显式（须点名）规则，按判定顺序排列（先命中先返回）。
#: 纯 ASCII 短词一律加 ASCII 边界（``(?<![a-z0-9])…(?![a-z0-9])``），避免
#: 命中 ``Seoul``/``leftover``/``boa`` 之类普通词；中文领域词用限定组合词
#: （如「专利围栏」「专利蒸馏」），避免「智能围栏」「蒸馏水」误触。
_EXPLICIT_RULES: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    (
        "docket",
        (
            "案卷",
            "patent-docket",
            "交底申请一起做",
            "从零出交底和申请",
            "一条龙",
            "会稿",
        ),
    ),
    ("divisional", ("分案",)),
    (
        "application",
        (
            "申请文件",
            "申请底稿",
            "申请材料",
            "patent-apply",
            "申请四件套",
            "四件套",
        ),
    ),
    (
        "chart",
        (
            "对照表",
            "claim chart",
            "claim-chart",
            "patent-chart",
            "无效对照",
            "侵权对照",
            r"(?<![a-z0-9])fto(?![a-z0-9])",
            r"(?<![a-z0-9])eou(?![a-z0-9])",
        ),
    ),
    ("map", ("专利地图", "案例地图", "patent-map", "patent map")),
    (
        "oa",
        (
            "审查意见",
            "审查答复",
            "驳回映射",
            "oa答复",
            "oa 答复",
            "答复oa",
            r"(?<![a-z0-9])oa(?![a-z0-9])",
        ),
    ),
    (
        "exam_policy",
        ("政策简报", "政策雷达", "patent-brief", "patent-exam-policy", "policy brief"),
    ),
    (
        "distill",
        (
            "专利蒸馏",
            "蒸文风",
            "蒸思路",
            "蒸一下文风",
            "蒸一下思路",
            "蒸馏档",
            "蒸馏包",
            "patent-distill",
        ),
    ),
    (
        "fence",
        (
            "专利布局",
            "专利围栏",
            "布局围栏",
            "族树",
            "保护型",
            r"1\+n",
            "/fence",
        ),
    ),
)

_DISCLOSURE_PATTERNS: Tuple[str, ...] = (
    "交底",
    "查新",
    "专利挖掘",
    "挖掘专利",
    "实用新型",
    "外观设计",
    "patent-disclosure",
    "disclosure",
)

_SEARCH_PATTERNS: Tuple[str, ...] = (
    "检索",
    "著录",
    "公开清单",
    "patent-search",
    "/patent-search",
)

_READER_PATTERNS: Tuple[str, ...] = (
    "读专利",
    "专利解读",
    "解读",
    "patent-read",
    "/patent-read",
    "公开号",
)


def _hit(text: str, patterns: Tuple[str, ...]) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def route_patent_request(text: str) -> Dict[str, Any]:
    """把用户请求文本路由到专利子技能。

    返回 ``{"skill", "explicit", "requires_explicit", "gate", "name", "note"}``；
    未命中 ``skill=None``。须点名的子技能只有在显式触发词命中时才会返回。
    """
    raw = str(text or "")
    norm = raw.lower()

    for skill_id, patterns in _EXPLICIT_RULES:
        if _hit(norm, patterns):
            meta = PATENT_SUBSKILLS[skill_id]
            return {
                "skill": skill_id,
                "explicit": True,
                "requires_explicit": True,
                "gate": meta["gate"],
                "name": meta["name"],
                "note": f"显式点名 → {meta['name']}（前置门禁：{meta['gate']}）",
            }

    # 开放路由：「查新」优先归交底（查新不进入检索包）。
    if "查新" in norm or _hit(norm, _DISCLOSURE_PATTERNS):
        return _open("disclosure", "交底包（开放路由）")
    if PUB_NUMBER_RE.search(norm) or _hit(norm, _READER_PATTERNS):
        return _open("reader", "解读包（开放路由）")
    if _hit(norm, _SEARCH_PATTERNS):
        return _open("search", "检索包（开放路由）")

    if "专利" in norm or "patent" in norm:
        return {
            "skill": None,
            "explicit": False,
            "requires_explicit": False,
            "gate": "",
            "name": "",
            "note": (
                "仅提到专利、未命中子技能：请说明意图（写交底 / 查新 / 检索 / 解读 / "
                "对照表 / 审查答复 …）；申请文件、案卷、蒸馏、地图、政策简报须点名。"
            ),
        }
    return {
        "skill": None,
        "explicit": False,
        "requires_explicit": False,
        "gate": "",
        "name": "",
        "note": "未命中专利路由",
    }


def _open(skill_id: str, note: str) -> Dict[str, Any]:
    meta = PATENT_SUBSKILLS[skill_id]
    return {
        "skill": skill_id,
        "explicit": False,
        "requires_explicit": False,
        "gate": meta["gate"],
        "name": meta["name"],
        "note": note,
    }


__all__ = [
    "PATENT_SUBSKILLS",
    "PUB_NUMBER_RE",
    "route_patent_request",
]
