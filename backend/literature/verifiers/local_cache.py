"""元数据查找缓存：SQLite 持久化 + 包装器。

- ``LocalCacheStore``：线程安全的 SQLite 缓存，键为 ``<source>:<cache-key>``。
- ``CachingVerifier``：把任意 ``MetadataLookup`` 用缓存包起来；缓存命中直接
  返回，缓存未命中时若 ``network_ok=False`` 则直接返回 ``None``（离线路径）。

默认位置：``~/.sage/citation_cache.db``，可由环境变量
``SAGE_CITATION_CACHE_PATH`` 覆盖。
"""

from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from backend.utils.sage_home import sage_home

from .base import CitationVerifier

_logger = logging.getLogger(__name__)

_ENV_CACHE_PATH = "SAGE_CITATION_CACHE_PATH"
_DEFAULT_RELATIVE = sage_home() / "citation_cache.db"
_DEFAULT_TTL_S = 7 * 24 * 3600  # 7 天
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_ARXIV_RE = re.compile(r"arxiv\.org/(?:abs|pdf)/([^/?#]+)")


def default_cache_path() -> Path:
    override = os.environ.get(_ENV_CACHE_PATH)
    if override and override.strip():
        return Path(override).expanduser()
    return _DEFAULT_RELATIVE


def citation_cache_key_for(paper: Any) -> str:
    """按 paper 生成稳定 cache key。

    优先级：DOI > arXiv id > 归一化标题 + 年份。
    """
    doi = (getattr(paper, "doi", None) or "").strip().lower()
    if doi:
        if doi.startswith("http://doi.org/"):
            doi = doi[len("http://doi.org/") :]
        elif doi.startswith("https://doi.org/"):
            doi = doi[len("https://doi.org/") :]
        elif doi.startswith("doi:"):
            doi = doi[len("doi:") :]
        return f"doi:{doi.strip()}"

    key = (getattr(paper, "paper_key", "") or "").strip()
    if key.lower().startswith("arxiv:"):
        return f"arxiv:{key[6:].strip().lower()}"
    match = _ARXIV_RE.search(getattr(paper, "url", "") or "")
    if match:
        return f"arxiv:{match.group(1).lower()}"

    title = (getattr(paper, "title", "") or "").strip().lower()
    normalized = _NON_ALNUM_RE.sub("", title)
    year = getattr(paper, "year", None) or ""
    return f"title:{normalized}|{year}"


class LocalCacheStore:
    """线程安全的 SQLite 元数据缓存。"""

    def __init__(
        self,
        path: Optional[Path] = None,
        ttl_s: int = _DEFAULT_TTL_S,
    ) -> None:
        self.path = Path(path or default_cache_path())
        self.ttl_s = ttl_s
        self._lock = threading.Lock()
        self._conn: Optional[sqlite3.Connection] = None

    def _connect(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(
                str(self.path),
                check_same_thread=False,
            )
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS metadata_cache("
                "key TEXT PRIMARY KEY,"
                "source TEXT NOT NULL,"
                "payload TEXT NOT NULL,"
                "cached_at REAL NOT NULL)"
            )
            self._conn.commit()
        return self._conn

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            cursor = conn.execute(
                "SELECT payload, cached_at FROM metadata_cache WHERE key = ?",
                (key,),
            )
            row = cursor.fetchone()
        if row is None:
            return None
        payload_text, cached_at = row
        if self.ttl_s and (time.time() - cached_at) > self.ttl_s:
            return None
        try:
            data = json.loads(payload_text)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def put(self, key: str, source: str, payload: Dict[str, Any]) -> None:
        if payload is None:
            return
        serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        with self._lock:
            conn = self._connect()
            conn.execute(
                "INSERT OR REPLACE INTO metadata_cache(key, source, payload, cached_at)"
                " VALUES (?, ?, ?, ?)",
                (key, source, serialized, time.time()),
            )
            conn.commit()

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                finally:
                    self._conn = None


class CachingVerifier:
    """把任意 metadata lookup 用缓存包装起来，实现离线 + 加速。

    - ``network_ok=True``：未命中缓存时调用 inner，并回写缓存。
    - ``network_ok=False``：离线/内网模式，缓存未命中直接返回 ``None``
      （不再触发外网请求，避免超时）。
    """

    def __init__(
        self,
        inner: CitationVerifier,
        store: LocalCacheStore,
        network_ok: bool = True,
    ) -> None:
        self.inner = inner
        self.store = store
        self.network_ok = network_ok
        self.name = inner.name

    def lookup(self, paper: Any) -> Optional[Dict[str, Any]]:
        key = f"{self.name}:{citation_cache_key_for(paper)}"
        cached = self.store.get(key)
        if cached is not None:
            return cached
        if not self.network_ok:
            return None
        try:
            result = self.inner.lookup(paper)
        except Exception as exc:  # noqa: BLE001 - 验证失败不应击穿流水线
            _logger.warning(
                "verifier %s failed for paper %s: %s",
                self.name,
                getattr(paper, "paper_key", "?"),
                exc,
            )
            return None
        if result is not None:
            try:
                self.store.put(key, self.name, result)
            except Exception:  # noqa: BLE001 - 缓存写入失败是次要问题
                _logger.warning("citation cache write failed", exc_info=True)
        return result
