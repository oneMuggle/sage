# Agent Hive P1-6：each 模式执行（各想各的 + 合成）+ 上游结果注入 实施计划

**Goal:** 让 `each=True` 的群按 dsh-Go「各想各的」语义工作：
1. `each` 群 `add_task` 自动展开为 **每座位一份任务副本**（`{base}-s{i}`，`for_seat` 锁定、无互相依赖——成员作答互不可见）**+ 一份合成任务**（任务 id=base，`needs`=全部副本、`for_seat`=第一个座位，标题 `合成：{title}`）；副本 done 后合成任务才就绪，由第一人汇总。
2. `build_room_task_goal` 注入**上游结果**：`needs` 中已 done 的任务把 `report.summary` 拼进 goal 的「【上游任务结果】」块 —— `needs` 依赖从"执行顺序"升级为"信息流"，each 合成任务因此拿到各成员结论（也惠及普通 needs 任务）。
3. `each` 群 `add_task` 不接受 `for_seat`（显式报错）；`needs`（若有）同时施加到副本与合成（合成 needs 并上副本）。

**Files:**
- `backend/orchestration/hive/room_service.py`：`add_task` each 展开逻辑（`_each_task_payloads` 纯函数 helper）。
- `backend/tools/hive_dispatch_tool.py`：`build_room_task_goal` 注入上游结果块。
- 测试：`backend/tests/unit/orchestration/test_hive_room_service.py`（each 展开/合成依赖/for_seat 拒绝）、`backend/tests/unit/test_hive_tools.py`（each 全流程：副本各自派发 done → 合成任务 goal 带上游摘要；普通 needs 注入）。
- 文档：方案 §7 注记 M5d 落地。

**Verify:** `cd backend && pytest tests/unit/orchestration/test_hive_* tests/unit/test_hive_* -q`；`ruff check .`；`architecture-check.mjs`；silent-exceptions。

- [x] `add_task` each 展开 + 测试
- [x] `build_room_task_goal` 上游结果注入 + 测试（each 合成全链路）
- [x] 收尾：回归 + lint/棘轮 + commit/push/PR body + 记忆
