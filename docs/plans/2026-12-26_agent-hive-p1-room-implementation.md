# Agent Hive P1：群（room）模式 MVP 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 落地"蜂巢"核心的群协作底座：事件记录 + 确定性投影、座位命名、CAS 任务变更、确定性派活建议（每人一次/`for` 指派/点名一次/失败转交 `tried`）与 REST API。对话侧工具与群页 UI 留作后续迭代。

**Architecture:** 新包 `backend/orchestration/hive/`（对标 dsh-Go `room.js` 记录+投影模型）：`room_projection.py` 纯函数把事件记录折叠成视图（与到达顺序无关、CAS 分支按固定规则裁决、落选保留 `others`）；`room_store.py` 落 SQLite（v54 迁移 `hive_rooms`/`hive_room_events`）；`room_service.py` 是命令面（open/say/add/change/paused/trouble/finished）；`room_scheduler.py` 纯函数出派活建议（不调用 LLM、不落状态）；`backend/api/hive_routes.py` 暴露 `/api/v1/hive/rooms/*`。

**Tech Stack:** Python 3.8 兼容；SQLite（`get_database()` + `_SQLITE_LOCK`）；FastAPI APIRouter；pytest。

**Spec:** `docs/plans/2026-12-26_multi-agent-collaboration-hive.md` §5 P1（#5/#6/#7 的确定性部分）与 §4.1 核心原则

## Global Constraints

- 新文件 < 800 行；`backend/main.py` 基线 2377（split 计数）——加 2 行（import + include_router）需等量合并 2 行注释；新迁移只追加在 `runner.py` 末尾（`register_migration(54, ...)`）。
- 纯函数模块（projection/scheduler/names）不得 import store/service；不触网、不调 LLM、不写库。
- 事件 `payload` 为 JSON dict；事件 ID 为 room 内单调 `e1, e2, ...`（逻辑时钟），`time` 用毫秒 epoch。
- 不得修改既有迁移文件；`hive_room_events` 建表用 `CREATE TABLE IF NOT EXISTS`（幂等）。
- 全部新代码 py3.8 兼容、ruff 0.4.4 通过、silent-exception 棘轮不增。

---

### Task 1: 迁移 v54（hive_rooms / hive_room_events）

**Files:**
- Create: `backend/data/migrations/v54_hive_rooms.py`
- Modify: `backend/data/migrations/runner.py`（顶部 import + 末尾 `register_migration(54, "hive_rooms", _v54_hive_rooms)`）
- Test: `backend/tests/unit/test_hive_migration.py`

**Interfaces:**
- Produces 表：`hive_rooms(room_id TEXT PK, title TEXT NOT NULL, cwd TEXT, each INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'open', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL, last_clock INTEGER NOT NULL DEFAULT 0, last_event_id TEXT, paused INTEGER NOT NULL DEFAULT 0, finished_at INTEGER)`；`hive_room_events(room_id TEXT NOT NULL, event_id TEXT NOT NULL, clock INTEGER NOT NULL, time INTEGER NOT NULL, by TEXT NOT NULL, on_rev TEXT, kind TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(room_id, event_id))` + 索引 `idx_hive_room_events_room(room_id, event_id)`。

- [ ] **Step 1: 写迁移**（`_v54_hive_rooms(conn)` 执行两条 `CREATE TABLE IF NOT EXISTS` + `CREATE INDEX IF NOT EXISTS`，末尾 `conn.commit()`；文件头 `# ruff: noqa: UP006, UP007, UP035`）。
- [ ] **Step 2: runner 注册**：`from backend.data.migrations.v54_hive_rooms import _v54_hive_rooms`；在 v53 的 `register_migration(...)` 之后追加 `register_migration(54, "hive_rooms", _v54_hive_rooms)`。
- [ ] **Step 3: 测试** `test_hive_migration.py`：`get_database().init_db()` 后两表存在（`sqlite_master`）、`PRAGMA table_info` 含关键列、再跑一次 `run_pending_migrations` 不报错（幂等）；MIGRATIONS 末项版本 == 54 且严格递增。
- [ ] **Step 4: 跑测试 + Commit**：`feat(hive): v54 迁移 —— hive_rooms / hive_room_events 事件表`

---

### Task 2: 投影纯函数 `room_projection.py`

**Files:**
- Create: `backend/orchestration/hive/__init__.py`（空 docstring）、`backend/orchestration/hive/room_projection.py`
- Test: `backend/tests/unit/orchestration/hive/test_room_projection.py`

**Interfaces:**
```python
EVENT_KINDS = ("open", "seat", "say", "add", "task", "paused", "trouble", "finished")
TASK_STATES = ("open", "doing", "need", "done")

def project_room(events: Iterable[Dict[str, Any]]) -> Dict[str, Any]
# 返回 {"room_id","title","cwd","each","seats":{sid:{seat_id,name,agent_id}},"seat_order",
#       "tasks":{tid:{task_id,title,details,needs,for_seat,state,rev,assignee,tried,
#                      others,history,report?,made?}},"task_order","messages":[...],
#       "paused":bool,"troubles":[...],"finished":bool,"finished_event":str|None,"rev":str|None}
```
折叠规则（写进模块 docstring）：
- 事件按 `event_id` 数值后缀排序折叠（**与输入顺序无关**）。
- `add`：建任务 `state="open"`、`rev=event_id`；重复 task_id 忽略。
- `task` 变更 CAS：`on_rev is None` 或 `on_rev == task.rev` → 接受；否则按确定性裁决 `_change_wins`：新 change=`done` 胜；当前 `done` 不接受回退；其余按进度序 `open(0) < doing(1) = need(1)` 取 ≥ 者胜；同态后到者胜。落选记入 `task["others"]`（不丢）。
- 接受 `doing` → 从 `by`（`seat:<sid>`）或 payload.seat_id 取 assignee；`open` 清 assignee；`done` 记 report/made 并保留 assignee。
- 任何被接受的 `add`/`task` 变更使 `finished` 复位（**旧复核作废**）。
- `trouble`（带 seat_id+task_id）→ `task.tried` 追加 seat_id；若该 seat 正 doing 此任务 → 任务回 `open` 清 assignee（放回）。
- `finished`：仅当存在任务且全部 `done` 时置 `finished=True`、`finished_event=event_id`，否则忽略。

- [ ] **Step 1: 写失败测试**（basic fold；view 形状；乱序输入与顺序输入投影一致；add 重复忽略；CAS 接受/落选 others 保留（同 on_rev 两条分支、done 胜、done 不被回退）；done report/made；finished 仅全 done 生效且后续 task 变更使其作废；trouble 释放回 open + tried；paused 开合）。
- [ ] **Step 2: 实现 `project_room`**（纯函数、无 IO；`_event_seq(event_id)` 解析 `e<n>`，非法回退 0 并保持稳定排序）。
- [ ] **Step 3: 跑测试 + Commit**：`feat(hive): 群（room）事件确定性投影 project_room`

---

### Task 3: 座位命名 `room_names.py` + 派活规则 `room_scheduler.py`

**Files:**
- Create: `backend/orchestration/hive/room_names.py`、`backend/orchestration/hive/room_scheduler.py`
- Test: `backend/tests/unit/orchestration/hive/test_room_scheduler.py`

**Interfaces:**
```python
# room_names.py（主题命名，仿 dsh-Go room-names.js：蜜源植物主题）
SEAT_THEME_NAME = "蜜源植物"
SEAT_NAME_POOL = ("苜蓿","洋槐","椴树","紫云英","荆条","枣花","荔枝","龙眼","油菜花","薄荷",
                  "迷迭香","鼠尾草","薰衣草","向日葵","蒲公英","三叶草","苦荞","荞麦",
                  "柑橘","枇杷","乌桕","山茶","胡枝子","益母草")
def name_seats(count: int, existing: Iterable[str] = ()) -> List[str]  # 池内去重，超出补 蜂N

# room_scheduler.py（纯函数，不落状态）
def ready_task_ids(view) -> List[str]     # state=open 且 needs 全部 done（悬空 dep 永不就绪）
def idle_seat_ids(view) -> List[str]      # 无 doing 任务的座位（按 seat_order）
def suggest_next(view, offered=None, named=None) -> Optional[Dict[str, str]]
# {"task_id","seat_id","why":"offer"|"named"}；paused/finished/无 ready/无 idle → None
# offer：按 task_order 找第一个 ready 任务，候选=空闲且未 tried 且 (tid,sid) 不在 offered；
#        for_seat 任务仅该座位；取 seat_order 首位。
# named：所有候选都 offered 过 → 对第一个未 named 的 ready 任务点名第一候选，why="named"。
```

- [ ] **Step 1: 写失败测试**：name_seats 唯一/超池补名/避让 existing；ready_task_ids 依赖就绪与悬空；idle_seat_ids 排除 busy；suggest_next：for 限定、tried 跳过、offered 递增到 named、named 已点不再点、paused/finished → None、无 idle → None。
- [ ] **Step 2: 实现两模块**。**Step 3: 跑测试 + Commit**：`feat(hive): 群座位命名与确定性派活建议（每人一次/for/点名一次/tried）`

---

### Task 4: 存储 `room_store.py` + 服务 `room_service.py`

**Files:**
- Create: `backend/orchestration/hive/room_store.py`、`backend/orchestration/hive/room_service.py`
- Test: `backend/tests/unit/orchestration/hive/test_room_service.py`

**Interfaces:**
```python
class HiveRoomStore:
    def __init__(self) -> None: ...          # self.db = get_database()
    def create_room(self, *, title, cwd=None, each=False) -> Dict[str, Any]  # 返回 room row dict
    def append_event(self, room_id, kind, by, payload, on_rev=None, now_ms=None) -> Optional[Dict[str, Any]]
    def list_events(self, room_id, after_event_id=None) -> List[Dict[str, Any]]
    def get_room(self, room_id) -> Optional[Dict[str, Any]]
    def list_rooms(self, limit=100) -> List[Dict[str, Any]]
    def update_room_flags(self, room_id, *, paused=None, status=None, finished_at=None) -> None

class HiveRoomService:
    def __init__(self, store=None) -> None
    def open_room(self, title, seats, each=False, cwd=None, by="user") -> Dict[str, Any]   # 返回完整 view
    def say(self, room_id, text, by="user", to=None) -> Dict[str, Any]
    def add_task(self, room_id, title, details="", needs=None, task_id=None, for_seat=None, by="user") -> Dict[str, Any]
    def change_task(self, room_id, task_id, change, by="user", on_rev=None, report=None, made=None) -> Dict[str, Any]
    def set_paused(self, room_id, paused, by="user") -> Dict[str, Any]
    def trouble(self, room_id, reason, seat_id=None, task_id=None, by="user") -> Dict[str, Any]
    def finish(self, room_id, by="user") -> Dict[str, Any]
    def view(self, room_id) -> Optional[Dict[str, Any]]
    def suggest_next(self, room_id, offered=None, named=None) -> Optional[Dict[str, str]]
```
- seat_id 约定 `s1..sN`（open 时按顺序生成）；`by` 约定 `user` / `seat:<sid>`；任务 id 缺省 `t{n}`（room 内避重）。
- `add_task` 校验：title 非空；needs 必须引用**已存在**任务；用 `topology.build_waves` 检环（成环 → `ValueError("任务依赖成环: ...")`）。
- `change_task` 校验 change ∈ TASK_STATES、任务存在；`on_rev` 透传（CAS 由投影裁决）；`report` 压成 `{"summary", "checks"?, "remaining"?}`（有界）。
- 状态列同步：paused 事件后同步 `hive_rooms.paused`；`finish` 后若投影 `finished=True` 则 `status='finished', finished_at=now`；后续被接受的 task/add 使 finished 复位 → `status='open', finished_at=NULL`。

- [ ] **Step 1: 写失败测试**：open_room 建 2 席命名（s1/s2，中文名不重复、view.seats）；add_task 依赖校验/成环拒绝/重复 id 避让；say 截断与 to；change_task doing→done 带 report（assignee 推断自 `by="seat:s1"`）；CAS 冲突（先读 rev 再以旧 rev 写 → 落选进 others）；trouble 释放任务回 open 且 tried 记录；pause/finish 状态列同步与 finished 作废；list_rooms；未知 room → view None / 服务方法 `ValueError`。
- [ ] **Step 2: 实现 store + service**（store 全部经过 `_SQLITE_LOCK`；`append_event` 在锁内取 last_clock+1 写 `e{clock}` 并更新 room 行）。
- [ ] **Step 3: 跑测试 + Commit**：`feat(hive): 群存储与服务（open/say/add/change/trouble/paused/finish）`

---

### Task 5: REST API `hive_routes.py` + main.py 挂载

**Files:**
- Create: `backend/api/hive_routes.py`
- Modify: `backend/main.py`（import + include_router，等量合并 2 行注释保基线）
- Test: `backend/tests/unit/test_hive_routes_api.py`

**Interfaces:**
`router = APIRouter(prefix="/hive/rooms", tags=["hive"])`；端点（错误映射：`ValueError` → 400，未知 room → 404）：
- `POST ""` body `{title, seats:[{agent_id, name?}], each?=false, cwd?}` → view
- `GET ""` → `{"rooms":[...]}`
- `GET "/{room_id}"` → view
- `POST "/{room_id}/say"` `{text, to?}` → view
- `POST "/{room_id}/tasks"` `{title, details?, needs?, task_id?, for_seat?}` → view
- `POST "/{room_id}/tasks/{task_id}/change"` `{change, on_rev?, report?, by?}` → view
- `POST "/{room_id}/pause"` `{paused}` → view
- `POST "/{room_id}/trouble"` `{reason, seat_id?, task_id?}` → view
- `POST "/{room_id}/finish"` → view
- `GET "/{room_id}/next-offer"` → `{"offer": {...}|None}`

- [ ] **Step 1: 写 API 测试**（照 `test_orch_board_api.py` 模式：`httpx.AsyncClient(transport=ASGITransport(app=app))` + `_init_tmp_db`）：开房 → 加任务 → change doing/done → 404 未知房 → 400 非法 change/成环依赖 → next-offer 形状。
- [ ] **Step 2: 实现路由并挂载**（main.py import 行参照 `usage_router` 风格，`app.include_router(hive_router, prefix="/api/v1")`）。
- [ ] **Step 3: 验证**：`pytest tests/unit/test_hive_routes_api.py tests/unit/orchestration/hive -q`；`node scripts/architecture-check.mjs`；ruff。
- [ ] **Step 4: Commit**：`feat(hive): /api/v1/hive/rooms REST 端点 + main.py 挂载`

---

### Task 6: 收尾

- [ ] `docs/plans/2026-12-26_multi-agent-collaboration-hive.md` §7 的 M3 部分勾选并注明（投影/M4 服务与命名/M5 调度规则落地；UI 与对话侧工具/D 唤醒预算留后续）；本计划全部勾选。
- [ ] 回归：`cd backend && pytest tests/unit/orchestration/hive tests/unit/test_hive_migration.py tests/unit/test_hive_routes_api.py -q`；ruff；架构棘轮；silent-exceptions。
- [ ] Commit 文档勾选。

## 风险与备注

- 事件投影与到达顺序无关是硬约束（乱序输入测试锁死）；CAS 裁决规则写进 docstring 并有对应单测。
- `topology.build_waves` 已用于 orch 依赖图（`DependencyCycleError`）—— 复用而不新写检环。
- 不做（本计划范围外）：群页 UI、对话侧 `hive_*` 工具注册、唤醒预算/轮次上限 60、跨机同步、`each` 各想各的执行编排。
