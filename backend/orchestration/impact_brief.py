"""代码任务影响简报（Impact Brief）—— 确定性仓库种子 + 结构化解析（P2-Y）。

round5 批次 D（预研侦察）：对标 ZCode `feature-boundary-planner` 的 Impact
Brief（改动层级 / state owner / commit sink / 不变量 / 未决问题）与
claw-code TaskPacket（objective / scope / acceptance / verification）。

两部分：

1. 确定性仓库种子（不调 LLM）：``build_impact_seed`` 复用
   :func:`project_profiler.profile_project` 的仓库基础事实，并按目标关键词
   打分候选相关文件 / 测试；``render_impact_seed`` 渲染为紧凑文本，注入 code
   后端只读 scout 的用户消息作为侦察起点。
2. 结构化解析：``parse_impact_brief`` 从 scout 输出的 ``## 影响简报`` 小节
   保守解析出规范化键的 ``{key: [items]}``（中英文别名、多行值、未识别行
   入 notes、条数与字符上限）；无小节 / 畸形返回 None。

全链路 fail-open：任何异常由调用方降级为无简报，绝不阻塞 preflight。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from backend.services.project_profiler import (
    MAX_FILE_BYTES,
    SKIP_DIRS,
    SOURCE_LANGUAGES,
    is_sensitive_path,
    profile_project,
)

logger = logging.getLogger(__name__)

#: 种子文本注入 scout user 消息的字符上限。
IMPACT_SEED_MAX_CHARS = 1200
#: 目标关键词数量上限。
MAX_SEED_TERMS = 24
#: 候选相关文件上限。
MAX_SEED_CANDIDATE_FILES = 12
#: 候选相关测试上限。
MAX_SEED_CANDIDATE_TESTS = 8
#: 种子扫描遍历条目预算（防大仓库卡死）。
MAX_SEED_WALK_ENTRIES = 4000
#: 内容扫描读取文件数预算。
MAX_SEED_CONTENT_FILES = 400
#: 内容扫描读取总字节预算。
MAX_SEED_CONTENT_BYTES = 8 * 1024 * 1024
#: 单个候选术语在内容里的计分上限（出现 1-3 次各 +1）。
_MAX_CONTENT_HITS_PER_TERM = 3

#: 影响简报每字段条数上限。
IMPACT_BRIEF_MAX_ITEMS_PER_FIELD = 10
#: 影响简报单条字符上限。
IMPACT_BRIEF_MAX_ITEM_CHARS = 240
#: 影响简报总条数上限（跨字段）。
IMPACT_BRIEF_MAX_TOTAL_ITEMS = 48

_GOAL_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_./+-]*")
_CAMEL_PART_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z]|\d|\b)|[A-Z]?[a-z]+|[A-Z]+|\d+")

#: 常见英文停用词（不作为目标关键词）。
_GOAL_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "from",
        "into",
        "this",
        "that",
        "these",
        "those",
        "please",
        "help",
        "fix",
        "add",
        "bug",
        "error",
        "issue",
        "feature",
        "update",
        "change",
        "using",
        "use",
        "when",
        "what",
        "how",
        "why",
        "should",
        "could",
        "would",
        "not",
        "but",
        "are",
        "was",
        "were",
        "has",
        "have",
        "been",
        "will",
        "can",
        "may",
        "also",
        "then",
        "than",
        "there",
        "their",
        "about",
        "after",
        "before",
        "under",
        "over",
        "only",
        "more",
        "most",
        "some",
        "any",
        "all",
        "new",
        "old",
        "code",
        "file",
        "files",
        "line",
        "lines",
        "task",
        "goal",
        "test",
        "tests",
        "method",
        "function",
        "class",
        "module",
        "implement",
        "refactor",
        "debug",
        "make",
        "check",
        "need",
        "want",
        "does",
        "like",
        "just",
        "here",
    }
)

#: code 后端 scout system prompt 追加的「影响简报」输出契约。
IMPACT_BRIEF_SCOUT_SECTION = (
    "\n\n## 影响简报（Impact Brief）\n"
    "在上述结构化侦察小节之后，再输出一节「## 影响简报」（只写已由代码/工具"
    "证实的内容；每项一行 `- 键: 内容`，无内容的键省略；不做方案建议）：\n"
    "- 改动层级: presentation|option-source|draft-default|validation|"
    "commit-effect|persistence|recovery 中选一或多个\n"
    "- 目标: 改动意图一句话\n"
    "- 范围: 本次改动覆盖什么\n"
    "- 范围外: 明确不改什么\n"
    "- 状态归属: 状态/事实 → 权威 owner（文件:符号）\n"
    "- 提交汇点: 最终提交动作落到哪个 command/service/落点（文件:符号）\n"
    "- 不变量: 必须保持不变的行为或隔离边界\n"
    "- 受影响文件: 路径 — 为什么受影响\n"
    "- 受影响测试: 路径 — 覆盖点\n"
    "- 验收标准: 可验证的完成条件\n"
    "- 未决问题: 仍需确认的问题"
)


# ---------------------------------------------------------------------------
# 目标关键词提取
# ---------------------------------------------------------------------------


def _split_camel_and_snake(token: str) -> List[str]:
    parts: List[str] = []
    for chunk in token.split("_"):
        if not chunk:
            continue
        for piece in _CAMEL_PART_RE.findall(chunk):
            if piece:
                parts.append(piece.lower())
    return parts


def _add_term(out: List[str], seen: set, term: str) -> None:
    cleaned = (term or "").strip().strip("._-/")
    if len(cleaned) < 3 or cleaned.isdigit():
        return
    lowered = cleaned.lower()
    if lowered in _GOAL_STOPWORDS or lowered in seen:
        return
    seen.add(lowered)
    out.append(lowered)


def extract_goal_terms(goal: str, limit: int = MAX_SEED_TERMS) -> List[str]:
    """从目标文本提取代码相关关键词（供候选文件打分）。

    提取路径 / dotted 标识符 / 下划线 / CamelCase 词及其子词；过滤停用词
    与过短 token；小写去重保序，最多 ``limit`` 个。
    """
    if not goal or not goal.strip():
        return []
    out: List[str] = []
    seen: set = set()
    for match in _GOAL_TOKEN_RE.finditer(goal):
        raw = match.group(0).strip("._-/")
        if not raw:
            continue
        lowered = raw.lower()
        if "/" in raw or "." in raw:
            _add_term(out, seen, lowered)
            segments = [seg for seg in re.split(r"[/.]", raw) if seg]
            for seg in segments:
                _add_term(out, seen, seg)
                stem = seg.rsplit(".", 1)[0] if "." in seg else seg
                _add_term(out, seen, stem)
                for part in _split_camel_and_snake(seg):
                    _add_term(out, seen, part)
        else:
            _add_term(out, seen, lowered)
            for part in _split_camel_and_snake(raw):
                _add_term(out, seen, part)
        if len(out) >= limit:
            break
    return out[:limit]


# ---------------------------------------------------------------------------
# 候选文件扫描
# ---------------------------------------------------------------------------


def _is_test_path(rel: str) -> bool:
    lowered = rel.lower()
    parts = lowered.split("/")
    name = parts[-1]
    if name.startswith("test_") or name.endswith(
        (
            "_test.py",
            ".test.ts",
            ".test.tsx",
            ".spec.ts",
            ".spec.tsx",
            ".test.js",
            ".spec.js",
        )
    ):
        return True
    return "tests" in parts or "__tests__" in parts


def _path_score(rel: str, terms: Sequence[str]) -> Tuple[int, List[str]]:
    rel_lower = rel.lower()
    name = rel_lower.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0]
    score = 0
    matched: List[str] = []
    for term in terms:
        tscore = 0
        if term in (stem, name):
            tscore = 6
        elif term in name:
            tscore = 4
        elif term in rel_lower:
            tscore = 2
        if tscore:
            score += tscore
            matched.append(term)
    return score, matched


def _walk_repo(root: Path) -> Tuple[List[Tuple[str, int, str]], List[str]]:
    """有界遍历源码文件与测试路径（敏感路径 / 跳过目录排除）。"""
    source_files: List[Tuple[str, int, str]] = []
    test_paths: List[str] = []
    walked = 0
    root_str = str(root)
    for dirpath, dirnames, filenames in os.walk(root_str):
        dirnames[:] = sorted(
            name for name in dirnames if name not in SKIP_DIRS and not name.startswith(".")
        )
        for filename in sorted(filenames):
            walked += 1
            if walked > MAX_SEED_WALK_ENTRIES:
                return source_files, test_paths
            full = os.path.join(dirpath, filename)
            rel = os.path.relpath(full, root_str).replace(os.sep, "/")
            if is_sensitive_path(rel):
                continue
            language = SOURCE_LANGUAGES.get(Path(filename).suffix.lower())
            if not language:
                continue
            if _is_test_path(rel):
                test_paths.append(rel)
                continue
            try:
                size = (root / rel).stat().st_size
            except OSError:
                size = 0
            source_files.append((rel, size, language))
    return source_files, test_paths


def _match_candidate_tests(
    test_paths: Sequence[str],
    terms: Sequence[str],
    candidates: Sequence[Dict[str, Any]],
    max_tests: int,
) -> List[Dict[str, Any]]:
    stems: List[str] = []
    for item in candidates:
        name = str(item.get("path") or "").rsplit("/", 1)[-1].lower()
        stem = name.rsplit(".", 1)[0]
        if len(stem) >= 4 and stem not in stems:
            stems.append(stem)
    scored: List[Dict[str, Any]] = []
    for rel in test_paths:
        path_score, matched = _path_score(rel, terms)
        name = rel.rsplit("/", 1)[-1].lower()
        matched_list = list(matched)
        for stem in stems:
            if stem in name:
                path_score += 4
                if stem not in matched_list:
                    matched_list.append(stem)
        if path_score <= 0:
            continue
        scored.append(
            {"path": rel, "score": path_score, "matched_terms": matched_list[:6]}
        )
    scored.sort(key=lambda item: (-item["score"], item["path"]))
    return [
        {"path": item["path"], "matched_terms": item["matched_terms"]}
        for item in scored[:max_tests]
    ]


def scan_candidate_files(
    root: Union[str, Path],
    terms: Sequence[str],
    max_files: int = MAX_SEED_CANDIDATE_FILES,
    max_tests: int = MAX_SEED_CANDIDATE_TESTS,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """扫描候选相关文件 / 测试（确定性、有界；敏感路径与跳过目录排除）。

    打分：路径命中（文件名 fully 命中 6 / 文件名包含 4 / 路径包含 2）>
    内容命中（每术语最多 +3）；内容扫描有文件数 / 字节预算，按路径分排序
    优先读取。
    """
    try:
        root_path = Path(root).expanduser().resolve()
    except (OSError, RuntimeError):
        return [], []
    if not root_path.is_dir():
        return [], []
    term_list = [str(t).strip().lower() for t in terms if str(t).strip()]
    source_files, test_paths = _walk_repo(root_path)

    path_scores: Dict[str, Tuple[int, List[str]]] = {}
    for rel, _size, _language in source_files:
        path_scores[rel] = _path_score(rel, term_list)

    ordered = sorted(
        source_files,
        key=lambda item: (-path_scores[item[0]][0], len(item[0]), item[0]),
    )

    results: List[Dict[str, Any]] = []
    read_files = 0
    read_bytes = 0
    for rel, _size, language in ordered:
        score, matched = path_scores[rel]
        matched_list = list(matched)
        lines = 0
        if (
            term_list
            and read_files < MAX_SEED_CONTENT_FILES
            and read_bytes < MAX_SEED_CONTENT_BYTES
        ):
            try:
                with open(root_path / rel, "rb") as handle:
                    raw = handle.read(MAX_FILE_BYTES)
            except OSError:
                raw = b""
            read_files += 1
            read_bytes += len(raw)
            if raw:
                text = raw.decode("utf-8", errors="ignore").lower()
                lines = text.count("\n") + 1
                for term in term_list:
                    hits = text.count(term)
                    if hits:
                        score += min(hits, _MAX_CONTENT_HITS_PER_TERM)
                        if term not in matched_list:
                            matched_list.append(term)
        if score <= 0:
            continue
        results.append(
            {
                "path": rel,
                "language": language,
                "lines": lines,
                "score": score,
                "matched_terms": matched_list[:6],
            }
        )

    results.sort(key=lambda item: (-item["score"], item["path"]))
    candidates = results[:max_files]
    if not candidates:
        return [], []
    tests = _match_candidate_tests(test_paths, term_list, candidates, max_tests)
    return candidates, tests


# ---------------------------------------------------------------------------
# 仓库种子
# ---------------------------------------------------------------------------


def build_impact_seed(
    goal: str, workspace_root: Union[str, Path]
) -> Optional[Dict[str, Any]]:
    """确定性构建代码任务的影响简报种子（不调 LLM，失败返回 None）。"""
    try:
        root = Path(workspace_root).expanduser()
        if not root.is_dir():
            return None
        root = root.resolve()
        terms = extract_goal_terms(goal)
        profile = profile_project(root, include_samples=False, include_git=False)
        candidate_files, candidate_tests = scan_candidate_files(root, terms)
        return {
            "root": str(root),
            "tech_stack": list(profile.tech_stack)[:10],
            "frameworks": list(profile.frameworks)[:10],
            "build_commands": list(profile.build_commands)[:8],
            "test_frameworks": list(profile.test_frameworks)[:8],
            "lint_configs": list(profile.lint_configs)[:8],
            "directory_layout": list(profile.directory_layout)[:12],
            "terms": terms,
            "candidate_files": candidate_files,
            "candidate_tests": candidate_tests,
        }
    except Exception:  # noqa: BLE001 — 种子构建失败降级为无种子
        logger.warning("impact_brief: 仓库种子构建失败，跳过", exc_info=True)
        return None


def render_impact_seed(
    seed: Optional[Dict[str, Any]], max_chars: int = IMPACT_SEED_MAX_CHARS
) -> str:
    """把种子压缩渲染为注入 scout user 消息的紧凑文本（≤ max_chars）。"""
    if not isinstance(seed, dict) or max_chars <= 0:
        return ""
    lines: List[str] = []

    def _add_joined(label: str, values: Any, sep: str = "; ", limit: int = 8) -> None:
        if not isinstance(values, (list, tuple)):  # noqa: UP038 — py38 兼容
            return
        items = [str(v).strip() for v in values if str(v).strip()]
        if items:
            lines.append(f"- {label}: {sep.join(items[:limit])}")

    _add_joined("目标关键词", seed.get("terms"), sep=", ", limit=12)
    candidate_files = seed.get("candidate_files")
    if isinstance(candidate_files, list) and candidate_files:
        lines.append("- 候选相关文件（按目标关键词命中排序）:")
        for item in candidate_files[:MAX_SEED_CANDIDATE_FILES]:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "").strip()
            if not path:
                continue
            details: List[str] = []
            language = str(item.get("language") or "").strip()
            if language:
                details.append(language)
            line_count = item.get("lines")
            if isinstance(line_count, int) and line_count > 0:
                details.append(f"{line_count} 行")
            matched = item.get("matched_terms")
            if isinstance(matched, list) and matched:
                details.append("命中: " + ", ".join(str(t) for t in matched[:4]))
            suffix = f"（{'，'.join(details)}）" if details else ""
            lines.append(f"  - {path}{suffix}")
    candidate_tests = seed.get("candidate_tests")
    if isinstance(candidate_tests, list) and candidate_tests:
        test_paths: List[str] = []
        for item in candidate_tests[:MAX_SEED_CANDIDATE_TESTS]:
            if isinstance(item, dict):
                test_path = str(item.get("path") or "").strip()
            else:
                test_path = str(item).strip()
            if test_path:
                test_paths.append(test_path)
        if test_paths:
            lines.append("- 候选相关测试: " + "; ".join(test_paths))
    _add_joined("构建命令", seed.get("build_commands"), limit=6)
    _add_joined("测试框架", seed.get("test_frameworks"), limit=6)
    _add_joined("lint 配置", seed.get("lint_configs"), limit=6)
    _add_joined("技术栈", seed.get("tech_stack"), limit=6)
    text = "\n".join(lines)
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "…"


def summarize_impact_seed(seed: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """种子 → detail / client_meta 展示元数据（裁剪敏感/冗余字段）。"""
    if not isinstance(seed, dict):
        return {}
    candidate_files: List[Dict[str, Any]] = []
    for item in seed.get("candidate_files") or []:
        if not isinstance(item, dict):
            continue
        candidate_files.append(
            {
                "path": str(item.get("path") or ""),
                "language": str(item.get("language") or ""),
                "lines": int(item.get("lines") or 0),
                "matched_terms": [str(t) for t in (item.get("matched_terms") or [])][:6],
            }
        )
    candidate_tests: List[str] = []
    for item in seed.get("candidate_tests") or []:
        test_path = str(item.get("path") or "") if isinstance(item, dict) else str(item)
        if test_path:
            candidate_tests.append(test_path)
    return {
        "tech_stack": [str(v) for v in (seed.get("tech_stack") or [])][:10],
        "build_commands": [str(v) for v in (seed.get("build_commands") or [])][:8],
        "test_frameworks": [str(v) for v in (seed.get("test_frameworks") or [])][:8],
        "terms": [str(v) for v in (seed.get("terms") or [])][:MAX_SEED_TERMS],
        "candidate_files": candidate_files[:MAX_SEED_CANDIDATE_FILES],
        "candidate_tests": candidate_tests[:MAX_SEED_CANDIDATE_TESTS],
    }


# ---------------------------------------------------------------------------
# 影响简报解析
# ---------------------------------------------------------------------------

_SECTION_HEADER_RE = re.compile(r"^\s*#{1,4}\s*(?P<title>[^#\n]{1,40}?)\s*$")
_BRIEF_BULLET_RE = re.compile(r"^\s*(?:[-*•‣▪]|\d+[.)])\s*(?P<body>.+?)\s*$")
#: 键不含 `.` `/`（避免把延续行里的 `path:line` 误判为键值行）。
_BRIEF_KEY_RE = re.compile(r"^\s*(?P<key>[^:：./\n]{1,24}?)\s*[:：]\s*(?P<value>.*)$")

_BRIEF_SECTION_TITLES = frozenset({"影响简报", "impactbrief", "impact_brief"})


def _normalize_heading(text: str) -> str:
    return re.sub(r"\s+", "", (text or "").strip().strip("：:").strip().lower())


def _normalize_key(text: str) -> str:
    cleaned = (text or "").strip().strip("*`'\"()（）[]【】").strip()
    return re.sub(r"[\s_\-]+", "", cleaned).lower()


def _build_key_aliases() -> Dict[str, str]:
    aliases: Dict[str, Tuple[str, ...]] = {
        "change_layer": (
            "改动层级",
            "变更层级",
            "改动层面",
            "change layer",
            "change_layer",
            "changelayer",
        ),
        "objective": ("目标", "目标摘要", "改动意图", "objective"),
        "scope": ("范围", "scope"),
        "out_of_scope": (
            "范围外",
            "不涉及",
            "out of scope",
            "out_of_scope",
            "outofscope",
        ),
        "state_owners": (
            "状态归属",
            "状态 owner",
            "state owner",
            "state owners",
            "state_owner",
            "state_owners",
            "stateowner",
            "stateowners",
        ),
        "commit_sinks": (
            "提交汇点",
            "提交点",
            "commit sink",
            "commit sinks",
            "commit_sink",
            "commit_sinks",
            "commitsink",
            "commitsinks",
        ),
        "invariants": (
            "不变量",
            "必须保留的不变量",
            "必须保持不变的不变量",
            "invariant",
            "invariants",
        ),
        "affected_files": (
            "受影响文件",
            "影响文件",
            "affected file",
            "affected files",
            "affected_file",
            "affected_files",
            "affectedfile",
            "affectedfiles",
        ),
        "affected_tests": (
            "受影响测试",
            "影响测试",
            "affected test",
            "affected tests",
            "affected_test",
            "affected_tests",
            "affectedtest",
            "affectedtests",
        ),
        "acceptance_criteria": (
            "验收标准",
            "acceptance criteria",
            "acceptance_criterion",
            "acceptancecriteria",
            "acceptancecriterion",
        ),
        "unresolved_questions": (
            "未决问题",
            "待确认问题",
            "待决问题",
            "unresolved question",
            "unresolved questions",
            "unresolved_question",
            "unresolved_questions",
            "unresolvedquestion",
            "unresolvedquestions",
            "open questions",
            "openquestions",
        ),
    }
    mapping: Dict[str, str] = {}
    for field, names in aliases.items():
        for name in names:
            mapping[_normalize_key(name)] = field
    return mapping


_BRIEF_KEY_ALIASES = _build_key_aliases()


def _extract_brief_section_lines(raw: str) -> List[str]:
    lines = raw.splitlines()
    collected: List[str] = []
    in_section = False
    section_level = 0
    for line in lines:
        header = _SECTION_HEADER_RE.match(line)
        if header:
            title = _normalize_heading(header.group("title") or "")
            stripped = line.lstrip()
            level = len(stripped) - len(stripped.lstrip("#"))
            if title in _BRIEF_SECTION_TITLES:
                in_section = True
                section_level = level
                continue
            if in_section and level <= section_level:
                break
        if in_section:
            collected.append(line)
    return collected


def parse_impact_brief(raw: str) -> Optional[Dict[str, Any]]:
    """解析 scout 输出中的 ``## 影响简报`` 小节 → 规范化 ``{key: [items]}``。

    保守策略：只认 ``- 键: 值`` 形态的已知别名键；未知键行与无主自由行入
    ``notes``（绝不丢信息）；无小节或小节无内容 → None。每字段 ≤10 条、
    每条 ≤240 字符、总条数 ≤48。
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    section_lines = _extract_brief_section_lines(raw)
    if not section_lines:
        return None
    fields: Dict[str, List[str]] = {}
    notes: List[str] = []
    total = 0
    current: Optional[str] = None

    def _cap_text(text: str) -> str:
        if len(text) > IMPACT_BRIEF_MAX_ITEM_CHARS:
            return text[:IMPACT_BRIEF_MAX_ITEM_CHARS] + "…"
        return text

    def _append(field: str, text: str) -> None:
        nonlocal total
        value = _cap_text(text.strip())
        if not value:
            return
        bucket = fields.setdefault(field, [])
        if (
            len(bucket) >= IMPACT_BRIEF_MAX_ITEMS_PER_FIELD
            or total >= IMPACT_BRIEF_MAX_TOTAL_ITEMS
        ):
            return
        bucket.append(value)
        total += 1

    def _append_note(text: str) -> None:
        nonlocal total
        value = _cap_text(text.strip())
        if not value:
            return
        if (
            len(notes) >= IMPACT_BRIEF_MAX_ITEMS_PER_FIELD
            or total >= IMPACT_BRIEF_MAX_TOTAL_ITEMS
        ):
            return
        notes.append(value)
        total += 1

    for line in section_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            _append_note(stripped)
            current = None
            continue
        bullet = _BRIEF_BULLET_RE.match(line)
        body = bullet.group("body").strip() if bullet else stripped
        if not body:
            continue
        kv = _BRIEF_KEY_RE.match(body)
        if kv:
            field = _BRIEF_KEY_ALIASES.get(_normalize_key(kv.group("key") or ""))
            value = (kv.group("value") or "").strip()
            if field:
                current = field
                if value:
                    _append(field, value)
                continue
            _append_note(body)
            current = None
            continue
        if current is not None:
            _append(current, body)
        else:
            _append_note(body)

    result: Dict[str, Any] = {key: value for key, value in fields.items() if value}
    if notes:
        result["notes"] = notes
    return result or None


__all__ = [
    "IMPACT_BRIEF_MAX_ITEM_CHARS",
    "IMPACT_BRIEF_MAX_ITEMS_PER_FIELD",
    "IMPACT_BRIEF_MAX_TOTAL_ITEMS",
    "IMPACT_BRIEF_SCOUT_SECTION",
    "IMPACT_SEED_MAX_CHARS",
    "MAX_SEED_CANDIDATE_FILES",
    "MAX_SEED_CANDIDATE_TESTS",
    "MAX_SEED_CONTENT_BYTES",
    "MAX_SEED_CONTENT_FILES",
    "MAX_SEED_TERMS",
    "MAX_SEED_WALK_ENTRIES",
    "build_impact_seed",
    "extract_goal_terms",
    "parse_impact_brief",
    "render_impact_seed",
    "scan_candidate_files",
    "summarize_impact_seed",
]
