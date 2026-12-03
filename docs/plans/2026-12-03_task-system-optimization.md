# 任务系统优化方案（Task System Optimization v1）

> 基于 deepseek-harness / ZCode 参考，对 sage TEC 内核的补充优化。

## 背景与目标

sage 经 TEC M0–M4 已建立统一任务契约（TaskState/TaskKind/TaskSpec）、SQL CAS 防重、
crash recovery、token 核算。与 ZCode / deepseek-harness 对比，存在以下缺口：

| 维度 | 现状 | 参考实现 | 差距 |
|------|------|---------|------|
| 闲时任务 | 仅 Goal CONDITIONAL 模式 + Evolution catch-up | ZCode 独立 Off-Peak 排队系统 | 无通用"闲时执行"任务类型 |
| 后台任务 | 分散在 asyncio.Task dict / WakeScheduler / orchestration | deepseek-harness JobRegistry + owner 隔离 | 缺统一抽象 |
| Goal 生命周期 | PENDING→RUNNING→COMPLETED/FAILED/CANCELLED | deepseek-harness blocked/disarm | 缺中间态 |
| 定时任务可靠性 | 无 misfire 处理、无重试 | ZCode misfire grace + 指数退避 | 调度不可靠 |
| Wake 风暴 | 多作业完成时连续唤醒 | deepseek-harness maxConsecutiveWakes | 缺预算控制 |

**目标**：补齐上述缺口，使 sage 任务系统在四个维度达到参考项目水平。

## 涉及的文件与模块

### 新增文件
| 文件 | 职责 |
|------|------|
| `backend/domain/off_peak.py` | Off-Peak 任务域模型 |
| `backend/data/off_peak_repository.py` | Off-Peak SQLite 持久化 |
| `backend/services/off_peak_service.py` | Off-Peak 业务逻辑 |
| `backend/api/off_peak_router.py` | Off-Peak REST API |
| `backend/services/job_registry.py` | 统一后台作业注册表 |
| `backend/domain/job.py` | Job 域模型 |

### 修改文件
| 文件 | 变更 |
|------|------|
| `backend/domain/autonomous_goals.py` | 新增 BLOCKED / DISARMED 状态 + BlockReason |
| `backend/services/goal_service.py` | block()/disarm()/resume() 方法 |
| `backend/services/goal_continuation_driver.py` | 识别 BLOCKED/DISARMED 状态 |
| `backend/services/scheduler.py` | Misfire 策略 + 指数退避重试 |
| `backend/domain/scheduler.py` | MisfirePolicy 数据模型 |
| `backend/orchestration/wake_scheduler.py` | Wake 预算 + 通知路由 |
| `backend/services/task_core/__init__.py` | TaskKind 新增 OFF_PEAK |
| `backend/main.py` | 注册新路由、初始化 JobRegistry |
| `backend/api/__init__.py` | 挂载 off_peak_router |

## 技术方案

### M1：Off-Peak 闲时任务类型

**核心设计**：用户或 LLM 可提交"闲时执行"任务，任务排队等待 idle level 满足后自动 dispatch。

```python
# backend/domain/off_peak.py
class OffPeakStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

@dataclass
class OffPeakTask:
    task_id: str
    session_id: str
    title: str
    prompt: str
    status: OffPeakStatus
    idle_level_required: IdleLevel   # SHORT 或 DEEP
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    error: str | None
    resume_session: bool             # 是否恢复已有会话
    retry_count: int = 0
    max_retries: int = 3
```

**调度逻辑**：在现有 `AutonomousGoalScheduler` 的 5 分钟轮询中增加 off-peak 扫描：

```python
# 在 autonomous_goal_scheduler.py 中
async def _tick(self):
    # 现有 goal 扫描...
    # 新增：off-peak 扫描
    await self._dispatch_off_peak_tasks()

async def _dispatch_off_peak_tasks(self):
    current_idle = self.idle_detector.get_idle_level()
    due_tasks = self.off_peak_repo.claim_due(
        idle_level=current_idle,
        limit=2,  # 同时最多 2 个 off-peak 任务
    )
    for task in due_tasks:
        await self._execute_off_peak(task)
```

**API**：
- `POST /api/v1/off-peak/` — 创建闲时任务
- `GET /api/v1/off-peak/` — 列表（支持 status 过滤）
- `POST /api/v1/off-peak/{id}/cancel` — 取消
- `DELETE /api/v1/off-peak/{id}` — 删除

### M2：JobRegistry 后台任务抽象

**核心设计**：统一后台作业的注册、查询、取消，owner（session）隔离。

```python
# backend/domain/job.py
class JobKind(str, Enum):
    AGENT = "agent"
    BASH = "bash"
    SCRIPT = "script"

class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    KILLED = "killed"

@dataclass
class JobSnapshot:
    job_id: str
    kind: JobKind
    label: str
    owner_session_id: str
    status: JobStatus
    started_at: datetime
    elapsed_ms: int
    result_summary: str | None

# backend/services/job_registry.py
class JobRegistry:
    MAX_CONCURRENT_PER_OWNER = 4

    def start(self, spec: JobStart) -> JobHandle: ...
    def list_jobs(self, owner: str) -> list[JobSnapshot]: ...
    def cancel(self, job_id: str) -> None: ...
    def on_owner_disposed(self, session_id: str) -> None: ...
```

**与现有系统集成**：
- `agent_background.py` 的 `_BACKGROUND_TASKS` dict 改为通过 JobRegistry 注册
- `WakeScheduler` 消费 COMPLETION wake 时从 JobRegistry 查状态
- `task_core/run_ledger.py` 可选记录 JobRegistry 事件

### M3：Goal 细粒度生命周期

**扩展 GoalStatus**：

```python
class GoalStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    BLOCKED = "blocked"        # 新增：被阻塞（附原因码）
    DISARMED = "disarmed"      # 新增：解除自动续轮（状态保留）
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

@dataclass
class BlockReason:
    code: str    # "no-progress" | "round-limit" | "dependency-missing" | "user-request"
    detail: str
```

**新增操作**：
- `block(goal_id, reason)` — 标记阻塞，continuation driver 跳过
- `disarm(goal_id)` — 解除自动续轮（进程本地状态），Goal 仍 ACTIVE 但不自动执行
- `resume(goal_id)` — 从 BLOCKED/PAUSED 恢复到 RUNNING

**GoalContinuationDriver 适配**：
```python
def _should_continue(self, goal: Goal) -> bool:
    if goal.status in (GoalStatus.BLOCKED, GoalStatus.DISARMED):
        return False
    # 现有逻辑...
```

### M4：Misfire 处理 + 指数退避重试

**Misfire 策略**：

```python
# backend/domain/scheduler.py
@dataclass
class MisfirePolicy:
    grace_ms: int = 300_000       # 5 分钟宽限
    on_miss: str = "skip"         # "skip" | "run_late" | "expire"
```

在 `SchedulerService._fire()` 中检查：
```python
now_ms = int(time.time() * 1000)
scheduled_ms = int(task.next_run_at.timestamp() * 1000)
overdue_ms = now_ms - scheduled_ms

if overdue_ms > policy.grace_ms:
    if policy.on_miss == "skip":
        self._record_skip(task, reason="misfire_grace_exceeded")
        return
    elif policy.on_miss == "expire":
        self._mark_expired(task)
        return
    # "run_late" → 继续执行
```

**指数退避重试**：
```python
RETRY_BASE_MS = 30_000       # 30s
RETRY_CAP_MS = 900_000       # 15min
RETRY_MAX_ATTEMPTS = 5

def _compute_backoff(attempt: int) -> int:
    delay = min(RETRY_BASE_MS * (2 ** attempt), RETRY_CAP_MS)
    jitter = random.randint(0, delay // 4)
    return delay + jitter
```

在 `_fire()` 的 except 中区分瞬态/永久失败，瞬态失败自动重试。

### M5：Wake 预算 + 完成通知路由

**预算机制**：

```python
# backend/orchestration/wake_scheduler.py
MAX_CONSECUTIVE_WAKE_BUDGET = 3

class WakeScheduler:
    def __init__(self, store, resumer, *, injector=None, max_consecutive_wakes=MAX_CONSECUTIVE_WAKE_BUDGET):
        self._consecutive_wakes: dict[str, int] = {}   # session_id -> 已消耗次数
        self._deferred_notes: dict[str, list[str]] = {} # session_id -> 预算耗尽后暂存的通知

    async def _deliver(self, wake: Wake) -> str:
        # 1) 主 agent 正在跑 → 注入当前轮（不另起回合，也不消耗预算）
        if await self._inject(wake):
            return "inject"
        # 2) 预算内 → 另起一个唤醒回合（消耗 1 次预算）
        used = self._consecutive_wakes.get(wake.session_id, 0)
        if used < self.max_consecutive_wakes:
            await self.resumer(wake)
            self._consecutive_wakes[wake.session_id] = used + 1
            return "followup"
        # 3) 预算耗尽 → 暂存通知，等下一次投递时合并送出（不丢通知）
        self._defer(wake)
        return "deferred"

    def reset_wake_budget(self, session_id: str) -> None:
        """用户交互或手动 turn 后重置预算"""
        self._consecutive_wakes.pop(session_id, None)
```

**通知路由**：
- 主 agent idle → `followup()`（另起唤醒回合，消耗预算）
- 主 agent running → `inject()`（注入上下文，等本轮读到；不消耗预算）
- 预算耗尽 → `deferred`（暂存通知正文，下次投递时合并送出；不丢通知）

**"agent 是否在跑"的判定**：以 `inject_system_note()` 是否接受注入为准
（返回 False 即当前轮不接受 steer ⇒ agent 空闲）。不依赖 `sessions.run_status`
——该字段仅由旧 API 路由写入，唤醒触发的回合不会更新。

**预算重置时机**：用户回合开始时（`/chat/stream` 与 `/chat` 两个入口）调用
`reset_wake_budget()`。

**风暴窗口**：预算按 10 分钟（`_WAKE_STORM_WINDOW_S = 600.0`）窗口累计。窗口内
连续唤醒共享同一份预算；超窗无新唤醒则视为新一轮风暴，预算自动恢复 —— 防止
定时 / 周期唤醒被前一天的预算永久静音。

**暂存通知落盘保护**：
- `take_deferred_notes(session_id)` 取出并清空暂存通知（用户回合开始时并入
  本轮上下文：legacy 通过 `dynamic_context_parts`，hex 通过 `extra_system_messages`）；
- 该块无 source marker，不受 `apply_context_budget` 截断；
- 本轮投递失败时调用 `restore_deferred_notes(session_id, notes)` 放回暂存区，
  等下一次交互或下一条 wake 再送（不丢通知）；
- 暂存上限 20 条（`_MAX_DEFERRED_NOTES`），超出丢弃最旧的。

**唤醒回合 spawn**：resumer 契约"快速返回" —— 内部 `asyncio.create_task` 起
一个后台 turn（`name=f"wake-turn-{wake.id}"`），持有引用防 GC，完成即丢弃。
避免长回合（几分钟）阻塞整个唤醒消费循环（其他会话的 wake 全部排队等待）。

**注入路径保留**（H3）：`SageAgent.begin_accept_steer()` / `end_accept_steer()`
仅清 `_pending_user_messages`，不清 `_pending_system_notes` —— 后台任务完成通知
常在迭代边界之后才到达，若清空队列则通知静默消失。

## 实施步骤

- [x] M1：Off-Peak 闲时任务
  - [x] M1.1：域模型 `backend/domain/off_peak.py`
  - [x] M1.2：Repository `backend/data/off_peak_repository.py`
  - [x] M1.3：Service `backend/services/off_peak_service.py`
  - [x] M1.4：Router `backend/api/off_peak_router.py`
  - [x] M1.5：集成到 AutonomousGoalScheduler 调度循环
  - [x] M1.6：TaskKind.OFF_PEAK 注册
  - [x] M1.7：单元测试
- [x] M2：JobRegistry
  - [x] M2.1：域模型 `backend/domain/job.py`
  - [x] M2.2：JobRegistry `backend/services/job_registry.py`
  - [x] M2.3：改造 agent_background.py 接入 JobRegistry
  - [x] M2.4：owner 生命周期绑定
  - [x] M2.5：单元测试
- [x] M3：Goal 生命周期扩展
  - [x] M3.1：扩展 GoalStatus 枚举
  - [x] M3.2：GoalService 新增 block/disarm/resume
  - [x] M3.3：GoalContinuationDriver 适配
  - [x] M3.4：API 端点
  - [x] M3.5：单元测试
- [x] M4：Misfire + 重试
  - [x] M4.1：MisfirePolicy 数据模型
  - [x] M4.2：SchedulerService._fire() 增加 misfire 检查
  - [x] M4.3：指数退避重试逻辑
  - [x] M4.4：单元测试
- [x] M5：Wake 预算
  - [x] M5.1：WakeScheduler 增加预算计数
  - [x] M5.2：通知路由（followup vs inject）
  - [x] M5.3：单元测试

## 风险评估

| 风险 | 影响 | 缓解措施 |
|------|------|---------|
| Off-Peak 任务与 Goal 争抢执行资源 | 高 | Off-Peak 限制同时 2 个，Goal 优先 |
| JobRegistry 改造影响现有后台 agent | 中 | 渐进式接入，先注册不改变执行路径 |
| Goal 新状态导致 continuation driver 行为变化 | 中 | 新增状态默认走安全路径（不续轮） |
| Misfire grace 过长导致任务堆积 | 低 | 默认 5 分钟，可配置 |

## 依赖

- TEC M0-M4 已合并（前置条件已满足）
- SQLite 数据库迁移（off_peak_tasks 新表）
- 无新外部依赖
