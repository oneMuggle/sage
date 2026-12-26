# Agent Hive P1-2：对话侧（conductor）群协作工具 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans（独立小增量：新工具模块 + legacy_routes 接线 + 单测）

**Goal:** 让 conductor 在 multi 模式通过工具直接使用群协作底座（P1 已落地的 `HiveRoomService`）：开群、加任务、看视图、拿确定性派活建议、变更任务状态、发言、收口。

**Architecture:** 新模块 `backend/tools/hive_tools.py`：7 个 `BaseTool`（`hive_room_open/view/add_task/task_change/next_offer/say/finish`）懒构造 `HiveRoomService` 执行 + 纯函数 `format_room_summary(view)` 把投影视图压成适合 LLM 读的紧凑文本 + `register_hive_tools(agent)` 统一注册并补 `profile["tools"]` 白名单。接线点在 `backend/api/legacy_routes.py` multi 模式注册块（与 `dispatch_subagents` 同门，5 行，文件当前 3855/基线 3908 有 53 行余量）。不改 bundle / `ALL_BUILTIN_TOOL_NAMES` / 黄金快照（与 `send_message` 同款动态注册）。

**Spec:** `docs/plans/2026-12-26_multi-agent-collaboration-hive.md` §5 P1 #9 的对话侧部分（编排驱动：conductor 主持群）。

## Constraints

- 工具风险声明：变更类（open/add/change/say/finish）= `RiskClass.WRITE_LOCAL`；只读（view/next_offer）= `RiskClass.READ`。
- 错误映射：`ValueError` → `ToolResult(success=False, error=str(exc))`（不抛异常）。
- `format_room_summary` 纯函数、有界（任务 ≤30 行、消息 ≤5 条、单行截断）。
- py3.8 兼容；ruff 0.4.4；silent-exceptions 不增；新文件 < 800 行。

### Task 1: `backend/tools/hive_tools.py`

- [x] `format_room_summary(view) -> str`：`群「title」(room_id=…｜状态：进行中/已暂停/已收口[｜each 模式])` + 成员列表 `- s1 苜蓿（researcher）` + 任务板行 `- [state] t1 标题（assigned/needs/rev）` + 最近发言行。
- [x] 7 个工具类（`name/description/parameters` schema 紧凑）：
  - `hive_room_open{title, seats:[{agent_id,name?}], each?, cwd?}`
  - `hive_room_view{room_id}` → content `{"room_id","summary"}`
  - `hive_room_add_task{room_id, title, details?, needs?, task_id?, for_seat?}`
  - `hive_room_task_change{room_id, task_id, change(enum open/doing/need/done), on_rev?, report_summary?, made?, by?}`
  - `hive_room_next_offer{room_id, offered?: ["t1:s1"], named?: ["t1"]}` → content `{"room_id","offer"}`
  - `hive_room_say{room_id, text, to?, by?=conductor}`
  - `hive_room_finish{room_id}`
  变更/收口/发言类返回 `{"room_id","summary"}`（summary 含 room_id 便于串联）。
- [x] `register_hive_tools(agent) -> bool`：registry.register 7 工具 + profile.tools 追加缺名（幂等、防御无 registry）。
- [x] 测试 `backend/tests/unit/test_hive_tools.py`：summary 格式；open→add→doing→done→finish 全链路；next_offer 结构；错误映射（未知房 → success=False + room_not_found）；register 幂等/防御；风险声明断言。

### Task 2: legacy_routes 接线

- [x] `backend/api/legacy_routes.py` multi 块（`send_message` 注册段之后）加 5 行：注释 + `from backend.tools.hive_tools import register_hive_tools` + `register_hive_tools(agent)`（文件 3855 → 3860 ≤ 3908，无需腾行）。
- [x] 跑 `pytest tests/unit/test_legacy_build_dispatcher.py tests/unit/test_hive_tools.py`（若前者覆盖 multi 装配则补断言，否则仅回归）。

### Task 3: 收尾

- [x] ruff / architecture-check / silent-exceptions；方案文档 §7 备注 P1-2 进度；commit + push + PR body 更新。
