"""复杂计划强制审批门禁（M8）。

``OrchSettings.require_plan_approval_complex`` 打开后，``complexity_classify``
判定为 ``complex`` 的计划必须先经 ``confirmRun``（``POST /orch/runs/{id}/confirm``，
写 ``orch_runs.confirmed_at``）才允许派发子 agent。

复杂度来源：producer 侧 ``complexity_classify`` 的 **message 级**结论
（``simple|medium|complex``），随初始计划落到 ``orch_runs.plan_json["complexity"]``。
注意与 Planner **任务级** ``parameters["complexity"]``（``low|medium|high``）
量纲不同 —— 两者不可混用，门禁只认 message 级结论。
"""

from __future__ import annotations

import json
import logging
from typing import Optional

logger = logging.getLogger(__name__)

#: message 级复杂度 —— complex 触发强制审批门禁。
COMPLEX = "complex"

#: 门禁拦截时的错误前缀（与 budget_exceeded / wall_clock_exceeded 同构）。
BLOCK_PREFIX = "plan_approval_required"


def plan_complexity(plan_json: Optional[str]) -> Optional[str]:
    """从计划 JSON 读 message 级复杂度结论（无则 None）。

    兼容 ``None`` / 非 dict / 缺 ``complexity`` 键 / 非法 JSON —— 一律返回 None。
    """
    if not plan_json:
        return None
    try:
        raw = json.loads(plan_json)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    value = raw.get("complexity")
    if isinstance(value, str) and value.strip():
        return value.strip().lower()
    return None


def check_plan_approval(run_id: str) -> Optional[str]:
    """复杂计划未经 confirmRun 确认 → 返回拦截原因；否则 None。

    门禁默认关闭（``require_plan_approval_complex=False``）—— 此时恒返回 None，
    行为与接入前完全一致。

    判定失败顺序：
    - 配置读取失败 → None（无法判定门禁是否开启 → 视作关闭，避免误拦）。
    - 配置读取成功且门禁关闭 → None。
    - 门禁开启后：run 缺失 / 计划复杂度非 complex / 已确认 → None。
    - 门禁开启 + complex + 未确认 → 返回拦截原因。
    - 门禁开启后任何持久化读取失败 → 返回拦截原因（审批门禁 fail-closed
      —— 无法证明已批准 = 视为未批准，放行代价高于误拦）。
    """
    try:
        from backend.orchestration.orch_settings import load_orch_settings

        if not load_orch_settings().require_plan_approval_complex:
            return None
    except Exception:  # noqa: BLE001 —— 配置读取失败视为门禁关闭
        return None

    try:
        from backend.data.orch_run_repo import OrchRunRepository

        run = OrchRunRepository().get(run_id)
        should_block = (
            run is not None
            and plan_complexity(run.plan_json) == COMPLEX
            and run.confirmed_at is None
        )
        if not should_block:
            return None
    except Exception as exc:
        # 门禁开启后持久化读取失败 → fail-closed（无法证明已批准即视为未批准）。
        logger.warning(
            "强制审批门禁持久化读取失败，拦截派发 run=%s err=%s", run_id, exc
        )
        return _blocking_message()
    return _blocking_message()


def _blocking_message() -> str:
    return (
        f"{BLOCK_PREFIX}: 复杂计划必须经用户确认后才能派发子任务。"
        "请提示用户在计划卡片上点击「开始执行」完成确认后重试。"
    )


def enforce_plan_approval(run_id: str) -> None:
    """门禁执行：阻断时直接抛 ``ValueError``（与 budget_exceeded 同语义）。

    ``ChatDispatcher.dispatch()`` 在预算/墙钟守卫之后调用；拦截后 ``ValueError``
    文本作为工具错误返回 conductor 上下文，conductor 据此提示用户确认。
    """
    reason = check_plan_approval(run_id)
    if reason:
        raise ValueError(reason)
