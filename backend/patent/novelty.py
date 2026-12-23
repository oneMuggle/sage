# ruff: noqa: UP006, UP007, UP035, UP045
"""查新两轮召回 + D1 锁定 + 三态门禁（对标 ``prior_art_search.md``）。

确定性部分（无 LLM / 无网络）：

- ``merge_two_round_pool``：第一轮（手段词召回）与第二轮（分类号邻域）的候选
  按 ``pub_number``（回退 ``link``）去重合并；标注同分类号（``same_class``）；
  排序：同分类号优先 → 最早轮次 → 原序。
- ``select_pool``：按摘要精排 0–5 打分（5 同一技术问题且手段重叠 / 3 同领域 /
  1 仅关键词撞车 / 0 远领域噪声）；**无摘要条目封顶 2 分**；取 Top 6–8 精排池。
- ``select_d1``：D1 只从精排池选；**日期门**——候选须有 ``pub_date`` 且
  ``case_date`` 非空且 ``pub_date <= case_date`` 才可作 D1；合格集为空 →
  ``pinned=False``（即 ``D1=未钉住``）。
- ``evaluate_d1_gate``：三态门禁 ``过 / 带疑点过 / 不过``；「不过」仍成文但
  ``creative_downgrade=True``（创造性降级）。实质区别 = 至少一条特征行的
  「对比文献怎么做」与「本案怎么做」均非空且文本不同。
- ``check_feature_rows``：F 编号格式、同 F 号口径唯一（D2 补行允许复述）、
  「本案怎么做」非空。
- ``parse_feature_table`` / ``render_d1_report``：逐特征表 ↔ 定位稿 Markdown。

typing 一律 Py3.8 原生形态（``Dict`` / ``List`` / ``Optional`` / ``Tuple``）。
"""
from __future__ import annotations

import datetime
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

GATE_PASS = "过"
GATE_DOUBT = "带疑点过"
GATE_FAIL = "不过"

EVIDENCE_LEVELS: Dict[str, str] = {
    "abstract": "摘要",
    "partial": "公开文本未通读",
    "full": "公开文本已通读",
}

NO_ABSTRACT_SCORE_CAP = 2
POOL_TOP_MIN = 6
POOL_TOP_MAX = 8
SCORE_MIN = 0
SCORE_MAX = 5

_FEATURE_ID_RE = re.compile(r"^F\d+$")
_SPACE_RE = re.compile(r"\s+")
_DATE_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$"),
    re.compile(r"^(\d{4})[-/.](\d{1,2})$"),
    re.compile(r"^(\d{4})$"),
    re.compile(r"^(\d{4})(\d{2})(\d{2})$"),
    re.compile(r"^(\d{4})年(\d{1,2})月(?:(\d{1,2})日)?$"),
)
_D1_LITERATURE_RE = re.compile(r"D1")


def _norm(text: Any) -> str:
    return _SPACE_RE.sub(" ", str(text or "").strip().lower())


def _date_key(value: Any) -> Optional[Tuple[int, int, int]]:
    """严格解析 ``YYYY-MM-DD`` / ``YYYY-MM`` / ``YYYY`` / ``YYYYMMDD`` /
    ``YYYY年M月D日``（也接受 ISO 时间前缀部分）；非法格式或不存在的日历日期
    （如 2-31）→ None（不静默折算为 1 月 1 日）。
    """
    raw = str(value or "").strip()
    if not raw:
        return None
    if "T" in raw:
        raw = raw.split("T", 1)[0].strip()
    for pattern in _DATE_PATTERNS:
        match = pattern.match(raw)
        if match is None:
            continue
        year = int(match.group(1))
        month = int(match.group(2)) if match.lastindex and match.lastindex >= 2 and match.group(2) else 1
        day = int(match.group(3)) if match.lastindex and match.lastindex >= 3 and match.group(3) else 1
        try:
            datetime.date(year, month, day)
        except ValueError:
            return None
        return (year, month, day)
    return None


def _pub_key(candidate: Dict[str, Any]) -> str:
    """候选去重键：公开号（大写去空白）→ 回退 link。"""
    pub = _SPACE_RE.sub("", str(candidate.get("pub_number") or "")).upper()
    if pub:
        return pub
    return str(candidate.get("link") or "").strip()


def _class_codes(candidate: Dict[str, Any]) -> List[str]:
    codes: List[str] = []
    for field in ("ipc_codes", "loc_codes"):
        codes.extend(_code_list(candidate.get(field)))
    return [code.upper() for code in codes]


def _code_list(value: Any) -> List[str]:
    """把分类号字段归一为字符串列表（字符串不拆字符）。"""
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if value is None:
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def merge_two_round_pool(
    round1: Sequence[Any],
    round2: Sequence[Any],
    class_codes: Sequence[str] = (),
) -> List[Dict[str, Any]]:
    """两轮候选去重合并（同分类号优先 → 最早轮次 → 原序）。"""
    wanted = {str(code).strip().upper() for code in class_codes or () if str(code).strip()}
    merged: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for round_no, items in ((1, round1 or ()), (2, round2 or ())):
        for raw in items or ():
            if not isinstance(raw, dict):
                continue
            key = _pub_key(raw)
            if not key:
                continue
            if key in merged:
                entry = merged[key]
                if round_no not in entry["rounds"]:
                    entry["rounds"].append(round_no)
                # 任一轮给了摘要/日期就补上（去重不丢字段）。
                for field in ("abstract", "pub_date", "link", "title"):
                    if not entry.get(field) and raw.get(field):
                        entry[field] = str(raw.get(field) or "").strip()
                # 合并分类号并重算 same_class（第二轮补齐分类号不能丢）。
                for field in ("ipc_codes", "loc_codes"):
                    combined = list(
                        dict.fromkeys(
                            list(entry.get(field) or []) + _code_list(raw.get(field))
                        )
                    )
                    entry[field] = combined
                if wanted and (set(_class_codes(entry)) & wanted):
                    entry["same_class"] = True
                continue
            entry = {
                "pub_number": str(raw.get("pub_number") or "").strip(),
                "title": str(raw.get("title") or "").strip(),
                "abstract": str(raw.get("abstract") or "").strip(),
                "ipc_codes": _code_list(raw.get("ipc_codes")),
                "loc_codes": _code_list(raw.get("loc_codes")),
                "pub_date": str(raw.get("pub_date") or "").strip(),
                "link": str(raw.get("link") or "").strip(),
                "rounds": [round_no],
                "same_class": bool(wanted and (set(_class_codes(raw)) & wanted)),
                "first_index": len(order),
            }
            merged[key] = entry
            order.append(key)
    pool = [merged[key] for key in order]
    pool.sort(
        key=lambda e: (not e["same_class"], min(e["rounds"]), e["first_index"])
    )
    return pool


def _score_value(raw: Any) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return SCORE_MIN
    return max(SCORE_MIN, min(SCORE_MAX, value))


def _lookup_score(scores: Any, candidate: Dict[str, Any], index: int) -> int:
    """scores 支持 list（按下标）或 dict（按 pub_number / key / 下标字符串）。"""
    if isinstance(scores, (list, tuple)):  # noqa: UP038
        if 0 <= index < len(scores):
            return _score_value(scores[index])
        return SCORE_MIN
    if isinstance(scores, dict):
        key = _pub_key(candidate)
        if key in scores:
            return _score_value(scores[key])
        pub = str(candidate.get("pub_number") or "").strip()
        if pub and pub in scores:
            return _score_value(scores[pub])
        for probe in (index, str(index)):
            if probe in scores:
                return _score_value(scores[probe])
    return SCORE_MIN


def select_pool(
    candidates: Sequence[Any],
    scores: Any,
    top: int = POOL_TOP_MAX,
) -> Dict[str, Any]:
    """摘要精排：无摘要封顶 2 分；按分降序（稳定排序 → 同分保持原序）取 Top。"""
    ranked: List[Dict[str, Any]] = []
    for index, raw in enumerate(candidates or ()):
        if not isinstance(raw, dict):
            continue
        score = _lookup_score(scores, raw, index)
        has_abstract = bool(str(raw.get("abstract") or "").strip())
        if not has_abstract:
            score = min(score, NO_ABSTRACT_SCORE_CAP)
        entry = dict(raw)
        entry["score"] = score
        entry["no_abstract"] = not has_abstract
        ranked.append(entry)
    ranked.sort(key=lambda e: -e["score"])
    limit = max(int(top or POOL_TOP_MAX), 1)
    return {
        "ranked": ranked,
        "top": ranked[:limit],
        "below_top": ranked[limit:],
    }


def select_d1(
    top_candidates: Sequence[Any],
    case_date: str = "",
) -> Dict[str, Any]:
    """从精排池锁定 D1（日期门：``pub_date <= case_date`` 才可作 D1）。"""
    case_key = _date_key(case_date)
    eligible: List[Tuple[int, int, Dict[str, Any]]] = []
    for index, raw in enumerate(top_candidates or ()):
        if not isinstance(raw, dict):
            continue
        if not str(raw.get("pub_number") or "").strip():
            continue  # 无公开号不可作 D1（不可引用）
        pub_key = _date_key(raw.get("pub_date"))
        if pub_key is None or case_key is None:
            continue
        if pub_key <= case_key:
            score = _score_value(raw.get("score", SCORE_MIN))
            eligible.append((-score, index, raw))
    if not eligible:
        return {
            "d1": None,
            "pinned": False,
            "pub_number": "",
            "label": "D1=未钉住",
            "background": list(top_candidates or ()),
        }
    eligible.sort(key=lambda item: (item[0], item[1]))
    chosen = eligible[0][2]
    others = [
        raw
        for raw in (top_candidates or ())
        if isinstance(raw, dict) and _pub_key(raw) != _pub_key(chosen)
    ]
    return {
        "d1": chosen,
        "pinned": True,
        "pub_number": str(chosen.get("pub_number") or "").strip(),
        "label": str(chosen.get("pub_number") or "").strip() or "D1=未钉住",
        "background": others,
    }


def _is_substantive(feature: Dict[str, Any]) -> bool:
    """实质区别：对比文献侧与本案侧均非空且文本不同。"""
    reference = _norm(feature.get("reference"))
    case = _norm(feature.get("case"))
    return bool(reference) and bool(case) and reference != case


def _targets_d1(feature: Dict[str, Any]) -> bool:
    """该特征行的对比文献是否落到 D1（未标注默认对 D1；D2 补行不算）。"""
    literature = str(feature.get("literature") or "").strip().upper()
    if not literature:
        return True
    return _D1_LITERATURE_RE.search(literature) is not None


def evaluate_d1_gate(
    pinned: bool,
    features: Sequence[Any],
    *,
    evidence_level: str = "abstract",
    two_equally_close: bool = False,
    far_field: bool = False,
    pioneering: bool = False,
) -> Dict[str, Any]:
    """D1 三态门禁：``过 / 带疑点过 / 不过``（不过仍成文但创造性降级）。"""
    level = str(evidence_level or "abstract").strip().lower()
    if level not in EVIDENCE_LEVELS:
        level = "abstract"
    substantive = [
        feature
        for feature in (features or ())
        if isinstance(feature, dict)
        and _is_substantive(feature)
        and _targets_d1(feature)
    ]
    if not pinned:
        return {
            "verdict": GATE_FAIL,
            "creative_downgrade": True,
            "evidence_level": level,
            "evidence_label": EVIDENCE_LEVELS[level],
            "reasons": ["D1=未钉住（未钉住最接近对比文件，创造性论述降级）"],
        }
    if not substantive:
        return {
            "verdict": GATE_FAIL,
            "creative_downgrade": True,
            "evidence_level": level,
            "evidence_label": EVIDENCE_LEVELS[level],
            "reasons": ["无落在具体对比文件不足上的实质区别（创造性论述降级）"],
        }
    doubts: List[str] = []
    if level != "full":
        doubts.append(f"证据级别仅达「{EVIDENCE_LEVELS[level]}」")
    if two_equally_close:
        doubts.append("两篇几乎一样近（出发点不稳）")
    if far_field:
        doubts.append("命中偏远近领域")
    if pioneering:
        doubts.append("开创性方案，最近一篇仍较远")
    if doubts:
        return {
            "verdict": GATE_DOUBT,
            "creative_downgrade": False,
            "evidence_level": level,
            "evidence_label": EVIDENCE_LEVELS[level],
            "reasons": doubts,
        }
    return {
        "verdict": GATE_PASS,
        "creative_downgrade": False,
        "evidence_level": level,
        "evidence_label": EVIDENCE_LEVELS[level],
        "reasons": ["D1 同一技术问题且有落到 D1 具体不足的实质区别"],
    }


def check_feature_rows(rows: Sequence[Any]) -> List[Dict[str, str]]:
    """逐特征表校验：F 号格式 / 同号口径唯一（D2 补行允许复述）/ 本案非空。"""
    findings: List[Dict[str, str]] = []
    seen: Dict[str, str] = {}
    for index, row in enumerate(rows or ()):
        if not isinstance(row, dict):
            findings.append(
                {"code": "malformed_row", "detail": f"行 {index + 1}: 条目必须是对象"}
            )
            continue
        fid = str(row.get("id") or "").strip()
        if fid and not _FEATURE_ID_RE.match(fid):
            findings.append(
                {
                    "code": "invalid_feature_id",
                    "detail": f"行 {index + 1}: 编号须为 F1/F2…（得到 {fid!r}）",
                }
            )
        case = str(row.get("case") or "").strip()
        if not case:
            findings.append(
                {"code": "missing_case", "detail": f"行 {index + 1}: 「本案怎么做」为空"}
            )
            continue
        if not fid:
            continue
        case_norm = _norm(case)
        literature = str(row.get("literature") or "").upper()
        previous = seen.get(fid)
        if previous is None:
            seen[fid] = case_norm
        elif previous != case_norm and "D2" not in literature:
            findings.append(
                {
                    "code": "feature_id_conflict",
                    "detail": f"{fid} 同号不同口径（全案 F 编号必须口径唯一）",
                }
            )
    return findings


def parse_feature_table(markdown: str) -> List[Dict[str, str]]:
    """从 Markdown 五列表解析特征行（跳过表头与分隔线）。"""
    rows: List[Dict[str, str]] = []
    for line in str(markdown or "").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 5:
            continue
        if not _FEATURE_ID_RE.match(cells[0]):
            continue
        rows.append(
            {
                "id": cells[0],
                "dimension": cells[1],
                "literature": cells[2],
                "reference": cells[3],
                "case": cells[4],
            }
        )
    return rows


def render_d1_report(
    *,
    gate: Dict[str, Any],
    evidence_level: str,
    d1: Optional[Dict[str, Any]],
    reason: str = "",
    rows: Sequence[Any] = (),
    notes: Sequence[str] = (),
) -> str:
    """渲染「查新与区别定位」稿：首行门禁状态 + 选定理由 + 逐特征表 + 特征一览。"""
    level = str(evidence_level or "abstract").strip().lower()
    if level not in EVIDENCE_LEVELS:
        level = "abstract"
    pub = ""
    if isinstance(d1, dict):
        pub = str(d1.get("pub_number") or "").strip()
    d1_label = pub or "D1=未钉住"
    lines: List[str] = [
        f"**门禁状态**：{gate.get('verdict', GATE_FAIL)} · "
        f"证据级别：{EVIDENCE_LEVELS[level]} · D1：{d1_label}",
    ]
    verdict_reasons = [str(item) for item in (gate.get("reasons") or ()) if str(item)]
    if verdict_reasons:
        lines.append("")
        lines.append("**门禁依据**：" + "；".join(verdict_reasons))
    if reason.strip():
        lines.append("")
        lines.append(f"**选定理由**：{reason.strip()}")
    clean_rows = [row for row in (rows or ()) if isinstance(row, dict)]
    if clean_rows:
        lines.append("")
        lines.append("| 编号 | 对比点 | 对比文献 | D1 / 对比文献怎么做 | 本案怎么做 |")
        lines.append("|------|--------|----------|---------------------|------------|")
        for row in clean_rows:
            lines.append(
                "| {} | {} | {} | {} | {} |".format(
                    str(row.get("id") or ""),
                    str(row.get("dimension") or ""),
                    str(row.get("literature") or "D1"),
                    str(row.get("reference") or ""),
                    str(row.get("case") or ""),
                )
            )
        lines.append("")
        lines.append("**特征一览**（后文只用这些中文简称）：")
        lines.append("")
        seen: Dict[str, bool] = {}
        for row in clean_rows:
            fid = str(row.get("id") or "").strip()
            if not fid or fid in seen:
                continue
            seen[fid] = True
            dimension = str(row.get("dimension") or "").strip()
            case = str(row.get("case") or "").strip()
            label = f"{fid} {dimension}：{case}" if dimension else f"{fid}：{case}"
            lines.append(f"- {label}")
    extra_notes = [str(item).strip() for item in (notes or ()) if str(item).strip()]
    if extra_notes:
        lines.append("")
        lines.extend(f"> {item}" for item in extra_notes)
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "EVIDENCE_LEVELS",
    "GATE_DOUBT",
    "GATE_FAIL",
    "GATE_PASS",
    "NO_ABSTRACT_SCORE_CAP",
    "POOL_TOP_MAX",
    "POOL_TOP_MIN",
    "SCORE_MAX",
    "SCORE_MIN",
    "check_feature_rows",
    "evaluate_d1_gate",
    "merge_two_round_pool",
    "parse_feature_table",
    "render_d1_report",
    "select_d1",
    "select_pool",
]
