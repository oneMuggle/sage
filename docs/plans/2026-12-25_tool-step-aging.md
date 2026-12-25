# 跨轮工具轨迹按龄降级（P1-2 后续项）

> 日期：2026-12-25
> 分支：`feat/context-tool-trace-aging`
> 状态：实施完成（待合并；合并后按规范删除本计划、内容已并入 §185 §8.23）

## 背景与目标

PR #4015（§185 §8.22）上线了跨轮工具轨迹回放：历史投影把带 `tool_calls`
的 assistant 步骤行展开为 `assistant(tool_calls) + tool` 消息序列，单结果
统一按 2000 字上限截断。遗留后续项 **P1-2 按龄降级**：更早轮次的工具结果
占据预算但复用价值递减（对齐 ZCode microcompact 清旧工具结果 / DSH pruner
/ openclaw cache-TTL 的思路）。

**目标**：

1. 按"轮龄"（该步骤行之后的 user 消息条数）分层降级单结果字符上限：
   age 0（最近一轮）用基础上限；age 1 折半；age ≥ 2 取 1/5（下限 100 字，
   不超过基础上限）。基础上限 `<=0`（不截断）时所有龄不截断。
2. 降级截断用独立标记 `…[早期工具结果已降级：原长 N 字符]…`（与当轮的
   `工具结果已截断` 区分，模型可感知旧结果被有损压缩）。
3. env 开关 `SAGE_REPLAY_TOOL_AGING`（默认开，`0/false/off/no` 关闭 →
   所有龄都用基础上限）。
4. 表投影 / 事件投影 parity 保持：年龄计算用同一纯函数，基于各自过滤后
   的投影序列（与 dedup 无关的原始 user 计数，两边同序同数据）。

## 涉及的文件与模块

| 层 | 文件 |
| --- | --- |
| 回放模块 | `backend/chat/tool_trace_replay.py`（`replay_tool_aging_enabled` / `replay_cap_for_age` / `compute_step_ages` / `aged` 标记） |
| 投影 | `backend/chat/history_context.py`（`db_rows_to_history` 过滤前置 + 年龄计算） |
| 投影 | `backend/chat/event_projection.py`（`events_to_history` 对称改造） |
| 测试 | `backend/tests/unit/test_tool_trace_replay.py`、`test_history_context.py`、`test_event_projection.py` |
| 文档 | `docs/technical/185-context-management-optimization.md`（§8.23） |

## 技术方案

### 1. `tool_trace_replay.py`

- `ENV_REPLAY_TOOL_AGING = "SAGE_REPLAY_TOOL_AGING"`；`replay_tool_aging_enabled()`
  （默认开）。
- `replay_cap_for_age(base_cap: int, age: int) -> int`：
  - `base_cap <= 0` → 0（不截断）；
  - `age <= 0` 或 aging 关闭 → `base_cap`；
  - `age == 1` → `max(base_cap // 2, min(base_cap, 100))`；
  - `age >= 2` → `max(base_cap // 5, min(base_cap, 100))`。
- `compute_step_ages(entries) -> List[int]`：纯函数。`entries` 为过滤后投影
  序列的 `(role, is_tool_step)` 列表；逆序遍历数 user 消息，返回每个
  tool_step 条目的 age 列表（与条目出现顺序一致）。
- `replay_tool_step(..., aged: bool = False)`：`aged=True` 时截断标记用
  `早期工具结果已降级`；`_cap_result_text(text, max_chars, aged=False)`。

### 2. 投影改造（两文件对称）

`db_rows_to_history` / `events_to_history` 由单遍循环改为：

1. 过滤遍：按现有规则（separator / `compacted_at` / 角色白名单 / 空 content）
   收集 `(role, content, tool_calls)` 投影序列；
2. `compute_step_ages` 得每步 age；
3. 输出遍：原 dedup 逻辑 + 回放（`max_result_chars=replay_cap_for_age(replay_cap, age)`、
   `aged=age > 0`、`step_index`/`seen_ids` 同原有状态）。

### 3. 安全网

- `truncate_history` / `find_balanced_cut` / `estimate_messages_tokens` 不变。
- parity：年龄与 base cap 均为序列确定性函数，两边一致。
- 失败语义不变：永不抛错。

## 实施步骤

- [x] 步骤 1：`tool_trace_replay.py` 增加 aging 三函数 + `aged` 标记
- [x] 步骤 2：`db_rows_to_history` 改造（过滤前置 + 年龄降级）
- [x] 步骤 3：`events_to_history` 对称改造（parity）
- [x] 步骤 4：单测 + parity 用例 + 回归（unit/chat、integration）
- [x] 步骤 5：文档 §8.23

## 风险评估与依赖

- **token 收益**：默认 2000 基础上限下，age 1 → 1000、age ≥ 2 → 400；
  老轮次结果 token 占用约降至 1/5，长会话回放成本受控。
- **回滚**：`SAGE_REPLAY_TOOL_AGING=0`（只关降级）/ `SAGE_REPLAY_TOOL_STEPS=0`
  （关整个回放）/ `SAGE_REPLAY_TOOL_RESULT_CHARS=0`（不截断）。
- **语义**：age 基于过滤后序列的 user 消息计数；与历史截断（truncate_history）
  独立（截断在 token 预算超限时从最旧丢整段）。
- 依赖：#4015 已合并 main（`5707c9c80`）；P2 附件跨轮引用已由 #4016
  的 `<session_attachments>` 清单覆盖，不在本批范围。
