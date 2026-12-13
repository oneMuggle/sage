"""闲时任务失败分类（O12）。

重试管线的分流依据：``transient`` 走既有指数退避重试；``permanent``
表示同一输入重试无意义（凭证/权限类错误），直接落 FAILED 不消耗重试。

与 ``backend.orchestration.failure_recovery.classify_failure`` 的区别：
那个是"错误字符串 → 前端恢复动作 chips"的展示分类；这里是
"异常对象 → 重试策略"的执行分类，基于异常类型而非文本嗅探。

分类保持保守：**只有明确无望的错误判为 permanent**，未知错误一律按
transient 处理，宁可多退避几次也不误杀可恢复任务。
"""

from __future__ import annotations

from backend.core.errors import LLMError, LLMErrorType

#: 分类取值。``permanent`` 与 ``backend.domain.off_peak.FAILURE_KIND_PERMANENT``
#: 对齐；``transient`` 不是落库的 failure_kind（可重试失败只记 error 文案）。
TRANSIENT = "transient"
PERMANENT = "permanent"


def classify_off_peak_failure(exc: BaseException) -> str:
    """把执行期异常分类为 ``'permanent'`` 或 ``'transient'``。

    permanent 仅限两类：

    - ``LLMError(type=AUTH_FAILED)``：API key 失效/无权限，重试不会自愈；
    - ``PermissionError``：本地文件/资源权限错误，需人工介入。

    其余（rate limited / server error / network / timeout / parsing /
    context overflow / unknown / 预算超限 / asyncio 超时）全部 transient。
    """
    if isinstance(exc, LLMError) and exc.type == LLMErrorType.AUTH_FAILED:
        return PERMANENT
    if isinstance(exc, PermissionError):
        return PERMANENT
    return TRANSIENT


__all__ = ["classify_off_peak_failure", "PERMANENT", "TRANSIENT"]
