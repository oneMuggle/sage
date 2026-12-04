# 任务系统下一轮优化（Task System v2 — B1 批次）

> 接续 M0–M5 / TEC L0–L5，针对"可靠性 / 可见性 / 可观测性"三类缺口实施 B1 批次。
> 参考 hermes-agent cron + idle_tasks + goals，ZCode task-output-contract + wake-plan，
> deepseek-harness goal 领域模型，以及 sage 现有缺口表（G1–G10）。

## 背景与目标

M0–M5 已交付：
- 统一任务契约（TaskState / TaskKind / TaskSpec）
- SQL 单飞认领 + lease 心跳
- 4 类调度适配器（Cron / IdleCondition / ContinuationDriver / Manual）
- Goal BLOCKED / DISARMED + BlockReason
- MisfirePolicy + 指数退避
- WakeScheduler 预算 + 风暴窗口 + 暂存通知

本轮目标：**B1 批次**（高价值 / 低难度 / 单分支 main 可独立落地）：

| 缺口 | 目标 | 涉及文件 |
|---|---|---|
| **G4** NotificationOutbox 缺 scheduled / off_peak kind；scheduled 走内存队列，重启丢通知 | outbox 支持两类新 kind + 幂等 push + 收编 scheduled | `notification_outbox.py`, `scheduler.py`, `scheduled_router.py`, `off_peak_service.py` |
| **G7** 缺"why didn't it run"诊断面；`/scheduled/health` 是静态 | 新增 `GET /api/v1/scheduled/doctor` 只读诊断端点 | `backend/api/scheduled_router.py`, `backend/services/scheduler_doctor.py`, `scheduler.py` |
| **G3 (后端)** OffPeakTask 有服务/REST/表，但无 LLM 工具、未纳入 UnifiedTaskSource | 新增 `enqueue_off_peak` LLM 工具；后端统一 off_peak 视图 | `backend/tools/off_peak.py`, `backend/api/off_peak_router.py`, `backend/tools/__init__.py` |

B2–B4（TaskRunLedger 接线、advance-before-execute、JobRegistry 收编、idle owner-union、stable blocker code、四态 verifier、psutil、incident 台账、goal 工具权限分级）留作后续批次。

## 涉及的文件与模块

### 新增文件
| 文件 | 职责 |
|---|---|
| `backend/services/scheduler_doctor.py` | 只读诊断聚合：misfire 跳过计数、claim 失败计数、最近 skipped 列表、下次 fire 列表、executor 注入状态 |
| `backend/tools/off_peak.py` | `enqueue_off_peak` LLM 工具（与 `schedule_task` 对称） |
| `backend/tests/unit/test_scheduler_doctor.py` | doctor 单元测试 |
| `backend/tests/unit/test_off_peak_tool.py` | LLM 工具单元测试 |
| `backend/tests/unit/test_tec_v2_outbox_idempotent.py` | 幂等 push + scheduled 收编测试 |

### 修改文件
| 文件 | 变更 |
|---|---|
| `backend/services/notification_outbox.py` | 新增 `push_scheduled_notification` / `push_off_peak_notification`；`_make_outbox_id` 改为确定性（去掉 ts+hex 后缀）；`push_notification` 改 `INSERT OR REPLACE` 实现幂等；`drain_outbox(kind=...)` 支持按 kind 过滤 |
| `backend/services/scheduler.py` | 删除 `_pending_notifications` 内存队列 + `drain_pending_notifications`；`_push_notification` 改调 `push_scheduled_notification`；新增 `_misfire_log` / `_claim_failures` ring buffer（各 50 条）；暴露 `get_doctor_snapshot()` 方法 |
| `backend/services/off_peak_service.py` | `_execute_task` 完成/失败处调 `push_off_peak_notification` |
| `backend/api/scheduled_router.py` | 新增 `GET /scheduled/doctor`；`GET /scheduled/notifications/pending` 改为从 outbox drain（payload 形状保持兼容） |
| `backend/api/off_peak_router.py` | 新增 `POST /off-peak/submit` 简化形状端点（LLM 友好） |
| `backend/tools/__init__.py` | 注册 `EnqueueOffPeakTool` |

## 技术方案

### T1（G4）Outbox 收编 scheduled + 幂等 push

**幂等键改动**：`_make_outbox_id(kind, ref_id)` 由
`f"notif_{kind}_{ref_id}_{ts}_{hex4}"` 改为确定性 `f"notif_{kind}_{ref_id}"`。
相同 kind+ref_id 的二次 push 走 `INSERT OR REPLACE` 覆盖原行 —— 不新增行，payload 更新。

**向后兼容**：旧 id 格式（带 `_ts_hex4` 后缀）不会被新 id 碰撞，两套可共存；
新 push 一律用确定性 id。旧行随自然 drain 逐渐退出。

**新 kind 接入**：
```python
# notification_outbox.py
def push_scheduled_notification(task_id, task_name, session_id, error):
    payload = {
        "kind": "scheduled_task",
        "task_id": task_id, "task_name": task_name, "session_id": session_id,
        "status": "failed" if error else "succeeded",
        "title": (f"❌ 定时任务失败：{task_name}" if error
                  else f"✅ 定时任务已完成：{task_name}"),
        "body": (error or "")[:120],
    }
    push_notification("scheduled_task", task_id, payload)

def push_off_peak_notification(task_id, title, error):
    payload = {
        "kind": "off_peak_task",
        "task_id": task_id, "title": title,
        "status": "failed" if error else "succeeded",
        "title_display": (f"❌ 闲时任务失败：{title}" if error
                          else f"✅ 闲时任务已完成：{title}"),
        "body": (error or "")[:120],
    }
    push_notification("off_peak_task", task_id, payload)
```

**scheduler 改造**：
- 删 `self._pending_notifications: List[Dict]` 与 `drain_pending_notifications()`
- `_push_notification(task, error)` 改调 `push_scheduled_notification(task.id, task.name, task.session_id, error)`
- 加两个 ring buffer（`collections.deque(maxlen=50)`）：
  - `_misfire_log.append({"task_id", "task_name", "at", "overdue_ms"})`
  - `_claim_failures.append({"task_id", "at"})`

**off_peak_service 改造**：`_execute_task` 成功处调
`push_off_peak_notification(task.task_id, task.title, None)`，
失败处调 `push_off_peak_notification(task.task_id, task.title, str(exc))`。

**drain 兼容**：现有 `GET /scheduled/notifications/pending` 是 Electron 消费
scheduled 通知的入口。`drain_outbox(kind="scheduled_task")` 按 kind 过滤 + mark
delivered，payload 形状与旧内存队列版本保持一致（`kind/task_id/task_name/session_id/status/title/body/created_at`）。

### T2（G7）doctor 只读诊断面

`GET /api/v1/scheduled/doctor` 返回：

```json
{
  "scheduler_started": true,
  "executor_injected": true,
  "total_tasks": 12,
  "enabled_tasks": 10,
  "disabled_tasks": 2,
  "apscheduler_jobs": 10,
  "misfire_skips_last_24h": 3,
  "claim_failures_last_24h": 0,
  "last_misfire_skips": [
    {"task_id": "...", "task_name": "...", "at": "2026-12-04T08:30:15+00:00", "overdue_ms": 420000}
  ],
  "next_fires": [
    {"task_id": "...", "task_name": "...", "next_run": "2026-12-04T09:00:00+00:00", "in_next_5m": true}
  ],
  "outbox_pending": 2,
  "outbox_kinds": {"goal": 1, "scheduled_task": 1, "off_peak_task": 0,
                   "background_task": 0, "evolution_task": 0}
}
```

实现：
- `scheduler.py` 新增 `get_doctor_snapshot() -> dict`：聚合 `self._tasks`、`self._misfire_log`、`self._claim_failures`、`self._scheduler.get_jobs()` 长度、`self._executor is not None`
- `scheduler_doctor.py` 聚合 scheduler snapshot + `outbox.pending_count(kind=...)`（每个 kind 一次 query）+ 总 `pending_count()`
- 所有数据只读、不涉及执行路径；不返回 prompt / content 等任务载荷，避免信息泄漏

### T3（G3 后端）Off-peak LLM 工具

```python
# backend/tools/off_peak.py
class EnqueueOffPeakTool:
    name = "enqueue_off_peak"
    description = "把'闲时执行'任务入队；agent 空闲时自动 dispatch"
    parameters = {
        "session_id": str,
        "title": str,
        "prompt": str,
        "idle_level": "short" | "deep" = "deep",
        "resume_session": bool = False,
    }
```

- 校验 session 存在 → 调 `off_peak_service.create_task(...)` → 返回 `{"task_id": ..., "status": "queued"}`
- 限 owner session 同时 QUEUED 上限 5（超限返回 `queue_full` 错误），防模型刷队列
- 在 `backend/tools/__init__.py` 注册到工具表

**简化 REST 端点**：`POST /api/v1/off-peak/submit` 接受 `{session_id, title, prompt, idle_level?, resume_session?}` 扁平形状（LLM 友好，不需嵌套 `time_window` 等 goal 字段）。

## 实施步骤

- [x] T1.1：`_make_outbox_id` 改确定性；`push_notification` 改 `INSERT OR REPLACE`
- [x] T1.2：新增 `push_scheduled_notification` / `push_off_peak_notification`
- [x] T1.3：新增 `drain_outbox(kind=...)` 按 kind 过滤
- [x] T1.4：`scheduler.py` 删除 `_pending_notifications` + `drain_pending_notifications`；`_push_notification` 改调 outbox
- [x] T1.5：`off_peak_service._execute_task` 完成/失败处 push outbox
- [x] T1.6：`scheduled_router.notifications/pending` 改走 outbox drain
- [x] T1.7：T1 单元测试（`test_tec_v2_outbox_idempotent.py`）
- [x] T2.1：scheduler 加 `_misfire_log` / `_claim_failures` ring buffer + `get_doctor_snapshot()`
- [x] T2.2：新建 `scheduler_doctor.py` 聚合函数
- [x] T2.3：`scheduled_router.py` 新增 `GET /scheduled/doctor`
- [x] T2.4：T2 单元测试（`test_scheduler_doctor.py`）
- [x] T3.1：新建 `tools/off_peak.py` 实现 `EnqueueOffPeakTool`
- [x] T3.2：注册到 `tools/__init__.py`（+ `tool_bundles.py` 新增 `off_peak` bundle）
- [x] T3.3：`off_peak_router.py` 新增 `POST /off-peak/submit`
- [x] T3.4：T3 单元测试（`test_off_peak_tool.py`）
- [x] T4：集成验证（起 backend，curl doctor / 提交 off-peak / push outbox）

## 验证记录

### 单元测试

| 文件 | 用例数 | 结果 |
|---|---|---|
| `backend/tests/unit/test_tec_v2_outbox_idempotent.py` | 22 | ✅ 全绿 |
| `backend/tests/unit/test_off_peak_tool.py` | 15 | ✅ 全绿 |
| `backend/tests/unit/test_scheduler_doctor.py` | 4 | ✅ 全绿 |
| 相关回归（`-k "off_peak or scheduler or outbox or notification or scheduled"`） | 192 | ✅ 全绿 |

### 集成验证（worktree 后端，端口 8989）

| 验证项 | 期望 | 实测 |
|---|---|---|
| `GET /api/v1/scheduled/doctor` | 返回 scheduler + outbox 聚合 | ✅ `scheduler_started=true`、`apscheduler_jobs=12`、`outbox_kinds` 5 类齐全 |
| `POST /api/v1/off-peak/submit` | 201 + task_id/status | ✅ 201，返回 `{"task_id":"3d7cb9fe-…","status":"queued",…}` |
| `GET /api/v1/off-peak/?session_id=…` | 列出任务 | ✅ 任务出现在列表中（前端 OffPeakTasks 页可见） |
| 队列上限 | 第 6 个 → 409 | ✅ #1–#5 全 201，#6 → 409「队列已满」 |
| Outbox 幂等 | 同 (kind, ref) 多次 push → 1 行 | ✅ 4 次 push 仍 1 行，payload 被覆盖为最后一次 |
| Outbox kind 白名单 | 未知 kind 拒绝入库 | ✅ 拒绝并记 warning |
| `enqueue_off_peak` 工具注册 | registry 可发现 + schema 合法 | ✅ `risk=write_local`，required=`[title, prompt]`，enum=`[short, deep]` |

### 实施过程中修正的缺陷

1. **`ToolResult` 无 `message` 字段** —— `backend/tools/base.py:30` 的 dataclass 只有
   `success` / `content` / `error` / `output`。原实现传 `message=` 抛
   `TypeError`。改为把人类可读摘要放进 `content["summary"]`。
2. **`IdleLevel` 导错模块** —— `OffPeakService.create_task` 期望
   `backend.domain.execution_conditions.IdleLevel`（`off_peak_service.py:52`），
   而非 `backend.domain.off_peak.IdleLevel`。传错枚举会触发 Pydantic 校验错误。
3. **`ToolExecutionContext` 清理需 Token** —— `reset_tool_context()` 要求
   `set_tool_context()` 返回的 `Token`；测试用 `try/finally` 逐个清理
   （与 `test_schedule_tool.py` 同款），避免 ContextVar 跨测试泄漏。
4. **`scheduled_tasks` / `background_tasks` 重复泄漏**（code-review HIGH-1/2）——
   `drain_outbox()` 不自动 mark delivered，连续两次调用返回重叠行集；
   Electron `collectNotificationItems` 合并且不去重，导致每条 scheduled_task
   通知弹两次 OS 通知。改为单次 drain + 按 kind 分区。
5. **`idle_level="none"` 绕过 REST 端点**（code-review HIGH-4）—— LLM 工具
   正确限制 `idle_level ∈ {short, deep}`，但 `POST /off-peak/submit` 和
   `POST /off-peak/` 都接受 `"none"`（`IdleLevel.NONE`），违反"闲时"语义。
   提取 `ALLOWED_SUBMIT_IDLE_LEVELS = frozenset({"short", "deep"})` 到域层
   统一校验。
6. **`push_off_peak_notification` 的 `title` 字段放 raw 标题**（code-review
   MEDIUM-1）—— Electron 用 `item.title` 作为显示文本；off_peak 的 payload
   却把 raw 任务名放 `title`、格式化字符串放 `title_display`（死字段）。改为
   与 `scheduled_task` 对齐：`title` 放 `✅/❌ 闲时任务已完成/失败：{name}`。
7. **`_record_misfire` 漏记 `run_late` 分支**（code-review MEDIUM-2）—— 方法
   签名接受 `action: Literal["skip","expire","run_late"]`，但 `run_late` 路径
   不调用。用户诊断"为什么我的任务晚了"时漏掉关键事件。
8. **off_peak 重试中发失败通知**（code-review MEDIUM-4）—— `_execute_task`
   异常处理无论是否终态都调 `_notify`。改为只在 `mark_failed`（超限重试）
   分支发通知。
9. **`MAX_QUEUED_PER_SESSION` 重复定义**（code-review MEDIUM-5）—— 工具
   `tools/off_peak.py` 和 router `off_peak_router.py` 各写一遍。提取到
   `backend.domain.off_peak.MAX_QUEUED_PER_SESSION`，双端引用同一常量。

## 风险评估

| 风险 | 影响 | 缓解 |
|---|---|---|
| 旧 outbox 行 id 格式与新格式共存，`INSERT OR REPLACE` 只覆盖同 id | 低 | 旧行自然 drain 后消失；新 push 一律用新 id；不会丢数据 |
| 删 `_pending_notifications` 影响 Electron 消费路径 | 中 | `GET /scheduled/notifications/pending` 保持路径与 payload 形状不变，仅切换底层到 outbox |
| doctor 端点信息泄漏（任务内容） | 低 | 只返回 task_id / task_name / 时间戳 / 计数，不返回 prompt / content |
| LLM 工具被模型滥用刷 off-peak 队列 | 低 | 限 owner session 同时 QUEUED 上限 5，超限返回错误 |

## 依赖

- M0–M5 已合并（前置条件已满足）
- 单分支 main 实施；win7 同步留作后续 cherry-pick 批次
- 无新数据库迁移（本轮不改 outbox schema，只改 push 幂等性）
- 无新外部依赖（psutil 留 B4）
