"""Citation verifier 抽象与结果形状。

可插拔的验证器让流水线能够在不同网络环境下对文献做元数据校验。
验证器协议与 :mod:`backend.literature.verify` 的 ``MetadataLookup`` 结构等价
（同步、基于 ``PaperRecord``），因此可以直接喂给 ``verify_run_metadata``。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class VerificationResult:
    """一次验证动作的产物。

    仅在需要比 ``MetadataLookup`` 默认 dict 更丰富语义时使用（例如
    adapter 提供的人工核验 URL，或缓存命中需要区分来源）。
    """

    verified: bool
    confidence: float
    source: str
    metadata: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def verified_match(
        cls,
        source: str,
        confidence: float,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "VerificationResult":
        return cls(
            verified=True,
            confidence=confidence,
            source=source,
            metadata=metadata or {},
        )

    @classmethod
    def verified_false(
        cls,
        source: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> "VerificationResult":
        return cls(
            verified=False,
            confidence=0.0,
            source=source,
            metadata=metadata or {},
        )

    @classmethod
    def error_result(cls, source: str, message: str) -> "VerificationResult":
        return cls(
            verified=False,
            confidence=0.0,
            source=source,
            error=message,
        )

    @classmethod
    def unverified(cls, reason: str) -> "VerificationResult":
        return cls(
            verified=False,
            confidence=0.0,
            source="none",
            error=reason,
        )


@runtime_checkable
class CitationVerifier(Protocol):
    """可喂给共识核验的元数据查找器。

    与 ``backend.literature.verify.MetadataLookup`` 结构等价：同步、
    返回 ``Optional[Dict]``，因此验证器既能走 consensus 链路，也能
    独立产出更丰富的 ``VerificationResult``（通过扩展方法）。
    """

    name: str

    def lookup(self, paper: Any) -> Optional[Dict[str, Any]]: ...
