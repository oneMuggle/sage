"""引用核验验证器包。

对外暴露：
- ``CitationVerifier`` Protocol + ``VerificationResult``
- ``VerifierRegistry`` / ``CitationVerificationRouter`` / ``build_lookups``
- ``NetworkEnvironment`` / ``detect_environment``
- ``LocalCacheStore`` / ``CachingVerifier`` / ``citation_cache_key_for``
"""

from __future__ import annotations

from .adapter import (
    AdapterCitationVerifier,
    build_adapter_verifiers,
    enrich_verdicts_with_adapter_urls,
)
from .base import CitationVerifier, VerificationResult
from .environment import (
    NetworkEnvironment,
    detect_environment,
    reset_environment_cache,
)
from .local_cache import (
    CachingVerifier,
    LocalCacheStore,
    citation_cache_key_for,
    default_cache_path,
)
from .registry import (
    CitationVerificationRouter,
    VerifierRegistry,
    VerifierSpec,
    build_lookups,
    default_config_path,
    detect_language,
    load_specs,
)

__all__ = [
    "AdapterCitationVerifier",
    "CitationVerificationRouter",
    "CitationVerifier",
    "CachingVerifier",
    "LocalCacheStore",
    "NetworkEnvironment",
    "VerificationResult",
    "VerifierRegistry",
    "VerifierSpec",
    "build_adapter_verifiers",
    "build_lookups",
    "citation_cache_key_for",
    "default_cache_path",
    "default_config_path",
    "detect_environment",
    "detect_language",
    "enrich_verdicts_with_adapter_urls",
    "load_specs",
    "reset_environment_cache",
]
