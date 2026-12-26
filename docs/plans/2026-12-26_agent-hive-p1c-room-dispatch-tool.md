# Agent Hive P1-3：群任务派发工具 `hive_room_dispatch_next` 实施计划

> 独立小增量：在 `backend/tools/hive_tools.py` 增加一个异步工具，把"派活建议 → doing → 子代理执行 → 回写 done / 失败 trouble 放回换人"闭环接通（轻量派发控制器，不做常驻循环 —— 由 conductor 逐次调用驱动）。

**Goal:** conductor 用一条工具调用完成"选任务+选座位+派子代理+回写任务板"。`dispatch` 的 task_id 用 `room-{tid}`（避开计划权威 `t1..tN` 命名空间）；成功后 `change_task(done)` 附 `report.summary`（优先子代理 `report`，退化输出/聚合摘要），失败后 `trouble(seat_id, task_id)`（任务回 open + 该座位记 tried → 下一次 `suggest_next` 自动换人，实现失败转交）。

**Files:** Modify `backend/tools/hive_tools.py`（+1 类 + 2 纯函数 helper + `register_hive_tools(agent, dispatcher=None)` 扩展）、`backend/api/legacy_routes.py`（调用行改传 dispatcher）、`backend/tests/unit/test_hive_tools.py`（+5 例）、`docs/plans/2026-12-26_multi-agent-collaboration-hive.md`（M5b 部分勾选）。

**Interfaces:**
```python
HIVE_DISPATCH_TOOL_NAME = "hive_room_dispatch_next"
def build_room_task_goal(view, tid, seat_id, task) -> str
def pick_dispatch_summary(state, aggregated) -> str
class HiveRoomDispatchNextTool(_HiveToolBase):   # async def execute
    def __init__(self, dispatcher: Any, service=None)
# content: {"room_id", "offer", "outcome": "done"|"trouble"|"conflict"|"error"|"none", "summary", ...}
def register_hive_tools(agent, dispatcher=None) -> bool  # dispatcher 有 dispatch 时补注册 dispatch 工具
```

- [x] 实现 + 测试：done 回写（report 摘要优先）、trouble 放回 + tried + 换座重派成功、无就绪 → none、dispatch 抛错 → trouble、conflict（service 桩 CAS 落选）、register 带/不带 dispatcher。
- [x] legacy_routes 调用行改 `register_hive_tools(agent, dispatcher)`（同行改动不增行）。
- [x] ruff（backend 目录 canonical 方式）/ architecture-check / silent-exceptions；commit + push + PR body 追加。
