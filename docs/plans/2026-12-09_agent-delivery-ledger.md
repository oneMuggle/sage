# P1-1 后台子代理结果持久交付账本

> 日期：2026-12-09
> 分支：`feat/agent-orch-round3-p1`（worktree `.worktrees/feat-agent-orch-round3-p1`）
> 来源：第三轮 8 项目对标 P1 闭环第一批（记忆 `sage-agent-orch-survey-round3-2026-12-08`）。参照 openclaw owed 结果账本、opencode job outbox、hermes claim_completion_delivery。

## 1. 背景

`agent(background=true)` 的后台子代理完成后，结果经 `_notify_main_agent → inject_system_note` 进入主 agent 的**内存**系统提示队列（`_pending_system_notes`），在下一迭代边界进入 LLM 上下文。两个真实丢失窗口：

1. 注入时 `inject_system_note` 返回 False（注入窗口已关闭 / 主 agent 已结束该 run）—— 通知被静默丢弃；
2. 通知已入内存但进程在下一迭代前崩溃/退出 —— 结果随内存消失。

JobRegistry 只持久化 `result_summary`（供任务中心展示），没有任何重投机制。本批次新增持久交付账本：完成事实先落库，投递成功后标记 delivered，未投递的在下一次会话轮次起始补达。

## 2. 目标

- 后台子代理的完成/失败/取消结果**先落库再生效**（write-ahead）。
- 主 agent 注入成功 → 立即标记 `delivered`；注入失败/无窗口 → 保持 `pending`。
- 下一次该会话的聊天轮次启动（`begin_accept_steer` 之后）自动补达 pending 笔记，并标记 delivered。
- 幂等：同一 `(session_id, handle_id, kind)` 只入账一次；补达只取一次。
- 全程 fail-open：账本任何异常不得影响后台任务收尾或聊天主链路。

不做（后续批次）：计划级 verifier、恢复 recipe/ledger、多实例投递租约（当前单写者 + `_SQLITE_LOCK` 足够；租约留待多进程接管时再加）。

## 3. 技术方案

### 3.1 迁移 v43 `backend/data/migrations/v43_agent_deliveries.py`

```sql
CREATE TABLE IF NOT EXISTS agent_deliveries (
  delivery_id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  stream_id TEXT,
  handle_id TEXT NOT NULL,
  job_id TEXT,
  kind TEXT NOT NULL,            -- completed | failed | cancelled
  description TEXT NOT NULL,
  content TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending',  -- pending | delivered | dropped
  created_at INTEGER NOT NULL,   -- epoch ms
  delivered_at INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_deliveries_dedupe
  ON agent_deliveries(session_id, handle_id, kind);
CREATE INDEX IF NOT EXISTS idx_agent_deliveries_pending
  ON agent_deliveries(session_id, status, created_at);
```

注册于 `backend/data/migrations/runner.py` v41 之后。

### 3.2 仓储 `backend/data/agent_delivery_repo.py`

- `record(...) -> Optional[str]`：`INSERT OR IGNORE`（唯一键去重）；返回新 `delivery_id`，重复返回 None；失败向上抛，调用方降级。
- `list_pending(session_id, limit=10)`：按 created_at 升序，只取 pending。
- `mark_delivered(delivery_id)` / `mark_dropped(delivery_id)`：状态迁移。
- 使用 `_SQLITE_LOCK` + `get_database()`（与 approval_decision_repo 同模式）。

### 3.3 生产端 `backend/tools/agent_background.py`

- `_notify_main_agent` 改为返回 `bool`（`inject_system_note` 是否接受；无 agent/异常 → False），并支持透传 `delivery_id`（签名探测，兼容旧 agent/测试桩）。
- 完成/失败/取消三条路径统一顺序（评审 HIGH/MED 修复）：
  1. `record(...)` 写 pending（write-ahead，先于 JobRegistry 终态与通知 claim）；
  2. `_claim_job_notification(job_id)` 命中 → 注入（携带 delivery_id）；未命中（owner Stop 抑制/重复）→ `mark_dropped`（可追溯、不再补达）；
  3. delivered **不在此标记** —— 由 drain 回执统一标记。
- 无 `session_id`（无会话上下文）时跳过账本（后台代理本就要求活跃流，属防御）。

### 3.4 消费端与 drain 回执

- `SageAgent.inject_system_note(content, delivery_id=None)`：队列元素 `(text, delivery_id)`；`_drain_pending_system_notes` 在笔记真正进入本轮上下文时调用 `set_delivery_ack` 注册的回执，批量标记 delivered（崩溃/回执失败在 drain 前 → 保持 pending，下一轮 at-least-once 重投）。
- `backend/api/chat_stream_support.py::deliver_pending_agent_notes(agent, session_id)`：
  - 在 `chat_stream_create` 的 `agent.begin_accept_steer()` 之后调用（此时注入窗口已打开）；
  - 注册 ack 回执（即使当前无 pending，本轮运行期新完成的后台结果同样走回执）；
  - 逐条构造补达文案并携带 delivery_id 注入；最多 10 条/轮，其余留待下一轮；整体 try/except fail-open。

### 3.5 测试

- `backend/tests/unit/test_agent_delivery_repo.py`：record 去重、list_pending 排序/上限、mark 状态迁移。
- `backend/tests/unit/test_agent_background_delivery.py`：完成→pending→drain 回执→delivered；注入拒绝→pending；失败/取消 kind；claim 未命中→dropped；账本抛异常→任务照常收尾。
- `backend/tests/unit/test_agent_delivery_preload.py`：补达携带 delivery_id + 回执后 delivered；拒绝/注入异常/list_pending 异常均 fail-open；二次补达不重投。
- `backend/tests/unit/test_agent_system_notes.py`：队列元组形态、drain 回执、回执异常不影响 drain。

## 4. 实施步骤

- [x] v43 迁移 + runner 注册
- [x] agent_delivery_repo（record/list_pending/mark_delivered/mark_dropped）
- [x] agent_background 生产端接线（三路径 + `_notify_main_agent` 返回 bool）
- [x] legacy_routes 补达 helper + 接线（begin_accept_steer 之后）
- [x] 三组单元测试
- [x] 后端定向测试 + ruff + py38 门禁 + 架构棘轮 + 迁移测试（版本集合）
- [x] 代码评审代理复审（WARNING：1 HIGH + 3 MEDIUM 已修复 —— delivered 改为 drain 回执标记、write-ahead 顺序统一、抑制→dropped、失败路径测试补齐）
- [ ] main PR + release/win7 cherry-pick 同步

## 5. 风险

| 风险 | 应对 |
| --- | --- |
<<<<<<< HEAD
| 迁移编号冲突（并发批次） | 开工时确认 v43 空闲（v42 已被 3B 同步占用）；win7 同步时两分支同号 |
=======
| 迁移编号冲突（并发批次） | 开工时确认 v43 空闲（v42 已被闲时去重占用）；win7 同步时两分支同号 |
>>>>>>> origin/main
| `inject_system_note` 返回 False 的旧调用方依赖 | 仅改 `_notify_main_agent` 内部返回；其余调用点不变 |
| 补达文案重复 | 唯一键 + delivered 标记；测试覆盖二次 preload 不重投 |
| 账本表膨胀 | 本轮只取 pending 前 10；dropped/过期清理留待后续（表小） |
| 测试桩签名 | `_notify_main_agent` 返回值改动只影响本模块内部与测试 |

## 6. 验收

- 后台子代理完成后进程立即退出 → 下一轮聊天自动收到「补达」笔记，且只收到一次。
- 注入窗口开着时行为与现状一致（下一迭代边界生效），账本状态速记为 delivered。
- 全部新增测试与既有后台子代理/编排测试全绿；双分支 CI 绿。
