# ruff: noqa: UP006, UP007, UP035, UP045
"""Passport 全文索引（PDF→文本 + FTS5 / 向量混合检索）。

把文献运行目录（``<run_dir>/pdf/`` 或 papers.jsonl 的 ``fulltext_path``）的全文
抽出来，切块后写入本地 SQLite 索引：

- ``chunks``：块文本 + 映射到的 ``paper_key``；
- ``chunks_fts``：FTS5（ASCII 词元 + CJK 二元组预分词，关键词通道总是可用）；
- ``vectors``：配置了 embedding 端点时写入向量，检索时与关键词通道做 RRF 融合；
- ``meta``：来源清单哈希（路径+mtime+size+embedding 模型），未变则复用缓存。

索引缓存在用户目录（``~/.sage/grounding-index/<sha1(run_dir)>/index.sqlite3``，
``SAGE_GROUNDING_INDEX_ROOT`` 可覆盖），不触碰护照/运行目录的受管文件。
所有失败路径 fail-open：抽取失败跳过单文档，检索异常返回空列表。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from backend.utils.sage_home import sage_home

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_CHARS = 800
DEFAULT_CHUNK_OVERLAP = 100
DEFAULT_TOP_K = 5
RRF_K = 60

#: 每个索引路径一把构建锁，避免同 run 的并发请求同时重建/互相删除 tmp 库。
_BUILD_LOCKS: Dict[str, threading.Lock] = {}
_BUILD_LOCKS_GUARD = threading.Lock()

_ASCII_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]+")
_NON_WORD_RE = re.compile(r"[^0-9a-z一-鿿]+")

#: 文本抽取器：``(path) -> str``；测试与调用方可注入。
Extractor = Callable[[Path], str]
#: 嵌入器：``(texts) -> List[List[float]]``；未配置时仅关键词通道。
Embedder = Callable[[List[str]], List[List[float]]]


@dataclass(frozen=True)
class FulltextHit:
    """一次全文检索命中的片段。"""

    paper_key: Optional[str]
    text: str
    score: float


def _get(obj: Any, key: str, default: Any = None) -> Any:
    value = (
        obj.get(key, default)
        if isinstance(obj, dict)
        else getattr(obj, key, default)
    )
    return value if value is not None else default


def locate_run_dir(path: Path) -> Optional[Path]:
    """从 passport 目录（``<run>/export/passport``）、export 或 run 目录定位 run。

    注意：生产护照目录自身含 ``papers.jsonl``，必须靠 ``manifest.json`` 排除，
    否则会把护照目录误当 run 目录、永远扫不到 ``<run>/pdf``。
    """
    candidate = Path(path)
    for _ in range(4):
        if candidate.is_dir():
            is_passport = (candidate / "manifest.json").is_file()
            has_run_marker = (
                (candidate / "export").is_dir()
                or (candidate / "pdf").is_dir()
                or ((candidate / "papers.jsonl").is_file() and not is_passport)
            )
            if has_run_marker:
                return candidate
        if candidate.parent == candidate:
            return None
        candidate = candidate.parent
    return None


def _normalize(text: str) -> str:
    return _NON_WORD_RE.sub("", (text or "").lower())


def _match_key(stem: str, titles: Sequence[Tuple[str, str]]) -> Optional[str]:
    normalized = _normalize(stem)
    if len(normalized) < 6:  # 过短文件名易误配，宁可保留无 key
        return None
    best: Optional[Tuple[int, str]] = None  # (标题归一长度, key)
    for title_norm, key in titles:
        if (
            title_norm
            and (normalized in title_norm or title_norm in normalized)
            and (best is None or len(title_norm) > best[0])
        ):
            best = (len(title_norm), key)
    return best[1] if best else None


def collect_sources(
    papers: Iterable[Any], run_dir: Path
) -> List[Tuple[Optional[str], Path]]:
    """收集全文来源：``fulltext_path`` 优先，其后扫描 ``<run_dir>/pdf``。

    返回 ``[(paper_key|None, path)]``，按 resolved 路径去重。
    """
    rows = [paper for paper in papers or () if paper]
    sources: List[Tuple[Optional[str], Path]] = []
    seen: set = set()
    run_root = Path(run_dir).resolve()

    for paper in rows:
        key = _get(paper, "paper_key")
        raw = _get(paper, "fulltext_path")
        if not key or not raw:
            continue
        path = Path(str(raw))
        if not path.is_file():
            continue
        resolved = path.resolve()
        try:
            resolved.relative_to(run_root)  # 只信任 run 目录内的全文路径
        except ValueError:
            logger.warning("fulltext_path 越出运行目录，跳过: %s", path)
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        sources.append((str(key), path))

    pdf_dir = Path(run_dir) / "pdf"
    if pdf_dir.is_dir():
        titles = [
            (
                _normalize(str(_get(paper, "title", "") or "")),
                str(_get(paper, "paper_key")),
            )
            for paper in rows
            if _get(paper, "paper_key")
        ]
        for path in sorted(pdf_dir.rglob("*.pdf")):
            resolved = path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            sources.append((_match_key(path.stem, titles), path))
    return sources


def extract_pdf_text(path: Path) -> str:
    """PyMuPDF 轻量文本抽取（懒加载；调用方负责容错）。"""
    import fitz  # noqa: PLC0415 — 懒加载，避免无 PDF 场景的导入成本

    parts: List[str] = []
    with fitz.open(str(path)) as document:
        for page in document:
            parts.append(page.get_text())
    return "\n".join(parts)


def extract_documents(
    sources: Sequence[Tuple[Optional[str], Path]],
    *,
    extractor: Optional[Extractor] = None,
) -> List[Tuple[Optional[str], str, str]]:
    """抽取来源文本；单文档失败跳过（fail-open）。"""
    extract = extractor or extract_pdf_text
    documents: List[Tuple[Optional[str], str, str]] = []
    for key, path in sources:
        try:
            text = extract(path)
        except Exception as exc:  # noqa: BLE001 — 单文档失败不得中断建索引
            logger.warning("全文抽取失败，跳过 %s: %s", path, exc)
            continue
        if text and text.strip():
            documents.append((key, text, str(path)))
    return documents


def chunk_text(
    text: str,
    *,
    chunk_chars: int = DEFAULT_CHUNK_CHARS,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> List[str]:
    """按段落聚合分块；超长段落滑窗切分（带 overlap）。"""
    normalized = re.sub(r"[ \t]+", " ", text or "")
    normalized = re.sub(r"\n{3,}", "\n\n", normalized).strip()
    if not normalized:
        return []
    paragraphs = [
        part.strip() for part in re.split(r"\n\s*\n", normalized) if part.strip()
    ]
    chunks: List[str] = []
    current = ""
    step = max(chunk_chars - overlap, 1)
    for paragraph in paragraphs:
        if len(paragraph) > chunk_chars:
            if current:
                chunks.append(current)
                current = ""
            start = 0
            while start < len(paragraph):
                chunks.append(paragraph[start:start + chunk_chars])
                start += step
            continue
        candidate = f"{current}\n\n{paragraph}" if current else paragraph
        if len(candidate) > chunk_chars:
            chunks.append(current)
            current = paragraph
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def _tokens(text: str) -> List[str]:
    """ASCII 词元（≥2 字符）+ CJK 二元组（单字片段保留单字）。"""
    lowered = (text or "").lower()
    tokens = [word for word in _ASCII_RE.findall(lowered) if len(word) >= 2]
    for run in _CJK_RE.findall(lowered):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[index:index + 2] for index in range(len(run) - 1))
    return tokens


def _fts_match_query(query: str) -> str:
    return " OR ".join(_tokens(query))


def _stat_source(path: str) -> Tuple[str, float, int]:
    try:
        stat = Path(path).stat()
        return (str(Path(path).resolve()), stat.st_mtime, stat.st_size)
    except OSError:
        return (path, 0.0, 0)


def _manifest_hash(stats: Sequence[Tuple[str, float, int]], embed_model: str) -> str:
    digest = hashlib.sha1()
    for path, mtime, size in sorted(stats):
        digest.update(f"{path}:{mtime}:{size}\n".encode())
    digest.update(embed_model.encode())
    return digest.hexdigest()


def _build_lock(index_path: Path) -> threading.Lock:
    key = str(Path(index_path).resolve())
    with _BUILD_LOCKS_GUARD:
        lock = _BUILD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _BUILD_LOCKS[key] = lock
        return lock


def build_fulltext_index(
    index_path: Path,
    documents: Sequence[Tuple[Optional[str], str, str]],
    *,
    embedder: Optional[Embedder] = None,
    embed_model: str = "none",
    manifest_hash: Optional[str] = None,
) -> int:
    """重建索引（原子替换）；返回写入的块数。异常时清理临时库并抛出。

    ``manifest_hash`` 缺省时按成功抽取的文档计算；调用方（ensure_*）应传入
    基于**全部来源**的哈希，保证部分 PDF 抽取失败时缓存仍能命中。
    """
    index_path = Path(index_path)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = index_path.with_name(
        f"{index_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
    )

    chunks: List[Tuple[int, Optional[str], str]] = []
    stats: List[Tuple[str, float, int]] = []
    next_id = 1
    for key, text, source in documents:
        stats.append(_stat_source(source))
        for chunk in chunk_text(text):
            chunks.append((next_id, key, chunk))
            next_id += 1

    conn = sqlite3.connect(str(tmp_path))
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, paper_key TEXT, text TEXT NOT NULL)"
        )
        conn.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(tokens)")
        conn.execute(
            "CREATE TABLE vectors (id INTEGER PRIMARY KEY, vector_json TEXT NOT NULL)"
        )
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO chunks(id, paper_key, text) VALUES (?, ?, ?)", chunks
        )
        conn.executemany(
            "INSERT INTO chunks_fts(rowid, tokens) VALUES (?, ?)",
            [(chunk_id, " ".join(_tokens(chunk))) for chunk_id, _, chunk in chunks],
        )
        if embedder is not None and chunks:
            try:
                vectors = embedder([chunk for _, _, chunk in chunks])
            except Exception as exc:  # noqa: BLE001 — 嵌入失败只关向量通道
                logger.warning("全文索引嵌入失败，仅保留关键词通道: %s", exc)
                vectors = []
            if len(vectors) == len(chunks):
                conn.executemany(
                    "INSERT INTO vectors(id, vector_json) VALUES (?, ?)",
                    [
                        (chunks[index][0], json.dumps(vector))
                        for index, vector in enumerate(vectors)
                        if vector
                    ],
                )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('manifest_hash', ?)",
            (manifest_hash or _manifest_hash(stats, embed_model),),
        )
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('embed_model', ?)", (embed_model,)
        )
        conn.commit()
    except BaseException:
        conn.close()
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    conn.close()
    tmp_path.replace(index_path)
    return len(chunks)


def _read_meta(index_path: Path, key: str) -> Optional[str]:
    try:
        conn = sqlite3.connect(str(index_path))
        try:
            row = conn.execute(
                "SELECT value FROM meta WHERE key = ?", (key,)
            ).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


def _fts_rankings(
    conn: sqlite3.Connection, query: str, limit: int
) -> List[Tuple[int, Optional[str], str]]:
    match = _fts_match_query(query)
    if not match:
        return []
    rows = conn.execute(
        """SELECT c.id AS id, c.paper_key AS paper_key, c.text AS text
           FROM chunks_fts f JOIN chunks c ON c.id = f.rowid
           WHERE chunks_fts MATCH ?
           ORDER BY rank LIMIT ?""",
        (match, limit),
    ).fetchall()
    return [(int(row["id"]), row["paper_key"], row["text"]) for row in rows]


def _vector_rankings(
    conn: sqlite3.Connection, query_vector: np.ndarray, limit: int
) -> List[Tuple[int, Optional[str], str]]:
    vector_rows = conn.execute("SELECT id, vector_json FROM vectors").fetchall()
    if not vector_rows:
        return []
    query_norm = float(np.linalg.norm(query_vector))
    if query_norm == 0.0:
        return []
    scored: List[Tuple[float, int]] = []
    for row in vector_rows:
        try:
            vector = np.asarray(json.loads(row["vector_json"]), dtype=float)
        except (TypeError, ValueError):
            continue
        norm = float(np.linalg.norm(vector))
        if norm == 0.0 or vector.shape != query_vector.shape:
            continue
        scored.append(
            (
                float(np.dot(query_vector, vector)) / (query_norm * norm),
                int(row["id"]),
            )
        )
    scored.sort(key=lambda item: item[0], reverse=True)
    results: List[Tuple[int, Optional[str], str]] = []
    for _score, chunk_id in scored[:limit]:
        row = conn.execute(
            "SELECT paper_key, text FROM chunks WHERE id = ?", (chunk_id,)
        ).fetchone()
        if row is not None:
            results.append((chunk_id, row["paper_key"], row["text"]))
    return results


def search_fulltext(
    index_path: Path,
    query: str,
    *,
    top_k: int = DEFAULT_TOP_K,
    embedder: Optional[Embedder] = None,
) -> List[FulltextHit]:
    """混合检索：FTS5 关键词 +（可选）向量，RRF 融合；任何异常返回空列表。"""
    index_path = Path(index_path)
    if not index_path.is_file():
        return []
    query_vector: Optional[np.ndarray] = None
    if embedder is not None:
        try:
            vectors = embedder([query])
            if vectors and vectors[0]:
                query_vector = np.asarray(vectors[0], dtype=float)
        except Exception as exc:  # noqa: BLE001 — 查询嵌入失败回退关键词通道
            logger.warning("全文查询嵌入失败，回退关键词通道: %s", exc)
    try:
        conn = sqlite3.connect(str(index_path))
        try:
            conn.row_factory = sqlite3.Row
            fts_rows = _fts_rankings(conn, query, top_k)
            vector_rows: List[Tuple[int, Optional[str], str]] = []
            if query_vector is not None:
                try:
                    vector_rows = _vector_rankings(conn, query_vector, top_k)
                except Exception as exc:  # noqa: BLE001 — 向量通道失败回退关键词
                    logger.warning("全文向量检索失败，回退关键词通道: %s", exc)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        logger.warning("全文索引读取失败: %s", exc)
        return []

    by_id = {str(row[0]): row for row in list(fts_rows) + list(vector_rows)}
    rankings = [
        [str(row[0]) for row in rows]
        for rows in (fts_rows, vector_rows)
        if rows
    ]
    if not rankings:
        return []
    from backend.agents.rrf import reciprocal_rank_fusion

    fused = reciprocal_rank_fusion(rankings, k=RRF_K, top_k=top_k)
    hits: List[FulltextHit] = []
    for item in fused:
        row = by_id.get(str(item.item_id))
        if row is None:
            continue
        hits.append(
            FulltextHit(
                paper_key=row[1], text=row[2], score=float(item.score)
            )
        )
    return hits


def _default_index_root() -> Path:
    env = os.environ.get("SAGE_GROUNDING_INDEX_ROOT")
    if env:
        return Path(env)
    return sage_home() / "grounding-index"


def ensure_passport_index(
    passport_dir: Path,
    papers: Iterable[Any],
    *,
    extractor: Optional[Extractor] = None,
    embedder: Optional[Embedder] = None,
    embed_model: str = "none",
    index_root: Optional[Path] = None,
) -> Optional[Path]:
    """确保护照全文索引存在（manifest 未变则复用）；无全文返回 None。"""
    run_dir = locate_run_dir(Path(passport_dir))
    if run_dir is None:
        return None
    sources = collect_sources(papers, run_dir)
    if not sources:
        return None
    manifest = _manifest_hash(
        [_stat_source(str(path)) for _, path in sources], embed_model
    )
    root = Path(index_root) if index_root is not None else _default_index_root()
    index_dir = root / hashlib.sha1(str(run_dir.resolve()).encode()).hexdigest()[:16]
    index_path = index_dir / "index.sqlite3"
    with _build_lock(index_path):
        if (
            index_path.is_file()
            and _read_meta(index_path, "manifest_hash") == manifest
        ):
            return index_path

        documents = extract_documents(sources, extractor=extractor)
        if not documents:
            return None
        try:
            build_fulltext_index(
                index_path,
                documents,
                embedder=embedder,
                embed_model=embed_model,
                manifest_hash=manifest,
            )
        except Exception as exc:  # noqa: BLE001 — 建索引失败不得阻塞写作/审稿
            logger.warning("全文索引构建失败: %s", exc)
            return None
        return index_path


__all__ = [
    "DEFAULT_TOP_K",
    "Embedder",
    "Extractor",
    "FulltextHit",
    "build_fulltext_index",
    "chunk_text",
    "collect_sources",
    "ensure_passport_index",
    "extract_documents",
    "extract_pdf_text",
    "locate_run_dir",
    "search_fulltext",
]
