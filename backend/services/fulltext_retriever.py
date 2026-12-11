# ruff: noqa: UP006, UP007, UP035, UP045
"""全文检索服务层：索引定位、默认 embedder、线程池异步封装（fail-open）。

- ``retrieve``：同步执行「确保护照索引 → 混合检索 → （可选）白名单过滤」；
- ``aretrieve``：线程池 + 总超时（``SAGE_GROUNDING_RETRIEVE_TIMEOUT``，默认 8s），
  超时/异常返回空列表，绝不阻塞写作与审稿主流程；
- ``default_embedder``：从 app_settings 的 embedding 端点配置构建 OpenAI 兼容
  嵌入函数；未配置返回 None（仅关键词通道）。
"""
from __future__ import annotations

import asyncio
import functools
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, List, Optional

from backend.literature.fulltext_index import (
    Embedder,
    Extractor,
    FulltextHit,
    ensure_passport_index,
    search_fulltext,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT_S = 8.0
_UNSET = object()

#: 专用有界线程池：超时无法取消线程，靠小池隔离，避免拖垮默认 executor。
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="fulltext-retrieve")


def _embedding_config() -> Optional[dict]:
    """读取 app_settings 的 embedding 端点配置（未配置/读取失败返回 None）。"""
    try:
        from backend.tools.workspace_index import load_embedding_config
    except Exception:  # noqa: BLE001 — 配置层不可用时按未配置处理
        return None
    try:
        return load_embedding_config()
    except Exception:  # noqa: BLE001
        logger.warning("读取 embedding 配置失败", exc_info=True)
        return None


def embed_model_name() -> str:
    config = _embedding_config() or {}
    return str(config.get("model") or "none")


def default_embedder() -> Optional[Embedder]:
    """按设置构建嵌入函数；未配置返回 None。"""
    config = _embedding_config()
    if not config:
        return None
    base_url = config.get("base_url")
    model = config.get("model")
    if not base_url or not model:
        return None
    api_key = config.get("api_key") or ""

    def _embed(texts: List[str]) -> List[List[float]]:
        import httpx

        from backend.wiki.embeddings import build_embed_request, parse_embed_response

        request = build_embed_request(
            SimpleNamespace(base_url=base_url, api_key=api_key, model=model, dim=0),
            list(texts),
        )
        response = httpx.post(
            request.url,
            json=request.body,
            headers=request.headers,
            timeout=30.0,
        )
        response.raise_for_status()
        return parse_embed_response(response.text)

    return _embed


def retrieve(
    passport_dir: Any,
    papers: Iterable[Any],
    query: str,
    *,
    allowed_keys: Optional[Iterable[str]] = None,
    top_k: int = 5,
    extractor: Optional[Extractor] = None,
    embedder: Any = _UNSET,
    embed_model: Optional[str] = None,
    index_root: Optional[Path] = None,
) -> List[FulltextHit]:
    """同步全文检索（供线程池调用）。``embedder=_UNSET`` 时使用默认配置。"""
    if embedder is _UNSET:
        embedder = default_embedder()
    if embed_model is None:
        embed_model = embed_model_name() if embedder is not None else "none"
    index_path = ensure_passport_index(
        Path(passport_dir),
        papers,
        extractor=extractor,
        embedder=embedder,
        embed_model=embed_model,
        index_root=index_root,
    )
    if index_path is None:
        return []
    depth = max(top_k * 3, top_k) if allowed_keys is not None else top_k
    hits = search_fulltext(index_path, query, top_k=depth, embedder=embedder)
    if allowed_keys is None:
        return hits[:top_k]
    allowed = {str(key) for key in allowed_keys}
    filtered = [hit for hit in hits if hit.paper_key and str(hit.paper_key) in allowed]
    return filtered[:top_k]


async def aretrieve(
    passport_dir: Any,
    papers: Iterable[Any],
    query: str,
    *,
    allowed_keys: Optional[Iterable[str]] = None,
    top_k: int = 5,
    **kwargs: Any,
) -> List[FulltextHit]:
    """异步全文检索：线程池执行 + 总超时；任何失败返回空列表。"""
    try:
        timeout = float(
            os.environ.get("SAGE_GROUNDING_RETRIEVE_TIMEOUT", DEFAULT_TIMEOUT_S)
        )
    except ValueError:
        timeout = DEFAULT_TIMEOUT_S
    loop = asyncio.get_running_loop()
    func = functools.partial(
        retrieve,
        passport_dir,
        papers,
        query,
        allowed_keys=allowed_keys,
        top_k=top_k,
        **kwargs,
    )
    try:
        return await asyncio.wait_for(
            loop.run_in_executor(_EXECUTOR, func), timeout=max(timeout, 0.01)
        )
    except asyncio.TimeoutError:  # noqa: UP041 — py3.10 下 wait_for 抛 asyncio.TimeoutError（3.11 才并入内置）
        logger.warning("全文检索超时（>%.1fs），跳过", timeout)
        return []
    except Exception as exc:  # noqa: BLE001 — 检索失败不得阻塞主流程
        logger.warning("全文检索失败，跳过: %s", exc)
        return []


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "aretrieve",
    "default_embedder",
    "embed_model_name",
    "retrieve",
]
