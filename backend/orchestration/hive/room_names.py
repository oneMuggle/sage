# ruff: noqa: UP006, UP007, UP035, UP045 — Python 3.8 兼容（win7 LTS）
"""群座位命名（Agent Hive P1）：中文主题名池（仿 dsh-Go ``room-names.js``）。

一个群用同一主题（默认"蜜源植物"——呼应蜂巢），同一群内不重名：池内按序
取未占用名，超池补「蜂N」。名字写进事件记录，人与 Agent 看到同一个。
"""

from __future__ import annotations

from typing import Iterable, List

#: 主题名（群名含汉字时用中文主题名 —— 本实现固定一个主题）。
SEAT_THEME_NAME = "蜜源植物"

#: 蜜源植物主题名池（24 个）。
SEAT_NAME_POOL = (
    "苜蓿",
    "洋槐",
    "椴树",
    "紫云英",
    "荆条",
    "枣花",
    "荔枝",
    "龙眼",
    "油菜花",
    "薄荷",
    "迷迭香",
    "鼠尾草",
    "薰衣草",
    "向日葵",
    "蒲公英",
    "三叶草",
    "苦荞",
    "荞麦",
    "柑橘",
    "枇杷",
    "乌桕",
    "山茶",
    "胡枝子",
    "益母草",
)


def name_seats(count: int, existing: Iterable[str] = ()) -> List[str]:
    """取 ``count`` 个未占用的座位名（池内顺序取，耗尽补 蜂N）。"""
    want = max(0, int(count))
    if want == 0:
        return []
    used = {str(x) for x in (existing or ()) if str(x)}
    out: List[str] = []
    for name in SEAT_NAME_POOL:
        if name in used:
            continue
        out.append(name)
        used.add(name)
        if len(out) >= want:
            return out
    n = 1
    while len(out) < want:
        cand = "蜂{}".format(n)
        n += 1
        if cand in used:
            continue
        out.append(cand)
        used.add(cand)
    return out


__all__ = ["SEAT_NAME_POOL", "SEAT_THEME_NAME", "name_seats"]
