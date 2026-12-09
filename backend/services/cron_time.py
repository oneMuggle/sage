"""时区感知的 cron 下次触发计算（S9）。

调度器此前统一用服务本地时区解释 cron。引入 per-job 时区后，next_run
必须在任务自己的墙钟语义下计算，并正确处理 DST：

- fall-back（重复小时）：同一墙钟时刻出现两次，取更早的候选（fold=0）；
- spring-forward（缺失小时）：墙钟时刻不存在，跳过当天继续迭代。

实现上用「墙钟上的 naive 时间」迭代 croniter（cron 本来就是墙钟语义），
再对每个候选做 ``localise(tz, fold=0)`` 与存在性往返判定。croniter 对
带 tzinfo 的输入在 DST 空洞处的行为因版本而异（有的产出伪时刻、有的把
缺失时刻顺移到跳变后），naive 迭代可以绕开这些差异。
"""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Optional

from croniter import croniter

#: spring-forward 跳过上限。正常最多跳过 1 个槽位（个别时区的历史/未来
#: 跳变可能连续缺失），64 次足以覆盖同时防止死循环。
MAX_DST_SKIP_ATTEMPTS = 64


def wall_clock_exists(dt: datetime) -> bool:
    """aware datetime 的墙钟时刻在该时区真实存在（非 DST 空洞）。"""
    if dt.tzinfo is None:
        return True
    roundtrip = datetime.fromtimestamp(dt.timestamp(), dt.tzinfo)
    return roundtrip.replace(tzinfo=None) == dt.replace(tzinfo=None)


def next_cron_ms(
    cron_expr: str,
    tz: tzinfo,
    now: Optional[datetime] = None,
) -> int:
    """下一次 cron 触发的 epoch 毫秒（按 ``tz`` 的墙钟语义）。

    Args:
        cron_expr: 5 段标准 cron。
        tz: 任务时区。
        now: 计算基准（默认当前时刻）；naive 时间按 ``tz`` 解释。

    Raises:
        ValueError: 连续 ``MAX_DST_SKIP_ATTEMPTS`` 个候选槽位均落在 DST
            空洞（异常时区数据或配置错误）。
    """
    if now is None:
        base = datetime.now(tz)
    elif now.tzinfo is None:
        base = now.replace(tzinfo=tz)
    else:
        base = now.astimezone(tz)
    iterator = croniter(cron_expr, base.replace(tzinfo=None))
    for _ in range(MAX_DST_SKIP_ATTEMPTS):
        naive = iterator.get_next(datetime)
        # fall-back 重复墙钟：fold=0 即更早的候选。
        candidate = naive.replace(tzinfo=tz, fold=0)
        if wall_clock_exists(candidate):
            return int(candidate.timestamp() * 1000)
    raise ValueError(
        f"no valid cron slot for {cron_expr!r} within "
        f"{MAX_DST_SKIP_ATTEMPTS} attempts (DST gap?)"
    )
