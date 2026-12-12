# v8 第二步：事件投影消费 surface_op（surface fold 投影）

> 对标 deepseek-harness surface shadowing 的第二步。第一步（P2-C，观测版）
> 已为压缩续接事件写入 `surface_op` 并完成 fold 对拍；本批让模型可见历史
> 投影真正消费它，消除事件投影与 messages 表在压缩场景的已知排序分歧。

## 背景与目标

P2-C 之后，压缩续接事件的 `message.appended` 携带
`surface_op = {op:"replace", start_seq, end_seq, shadowed_seqs, ...}`，
但 `event_projection.events_to_history` 仍按**事件追加顺序**输出，完全不读
`surface_op`。而 `messages` 表按 `created_at`（续接 = `first_kept - 1ms`）
把续接摘要排在保留尾**之前**。两条路径在真实压缩后不一致；现有
`test_event_projection.py` 用 `created_at = now + 100` 的人造数据把分歧
掩盖了。

目标：`events_to_history` 在事件流可完整折叠时按 **surface 顺序**输出
（续接摘要出现在被遮蔽前缀的位置，与 DB 契约一致）；任何不完整/异常
场景自动回退到现有追加序，绝不阻断聊天。

## 范围决定（实现语义）

1. **默认开启 + env kill switch**：`events_to_history(events, *,
   surface_fold=True)`；legacy `/chat/stream` 读
   `SAGE_EVENT_PROJECTION_SURFACE_FOLD`（默认 `"1"`，`"0"` 关闭）。
2. **完整性守卫（all-or-nothing）**：会话内任一条 `compaction.performed`
   带非空 `deleted_ids` 时，其 `continuation_id` 对应事件必须存在且携带
   合法 `replace` op，且其 `shadowed_seqs` 映射回的 id 集合 ==
   `deleted_ids`。任一不满足（旧会话无 op、`build_replace_op` 当时返回
   None、事件缺失、`drop_excluded` 删除端点、100k 事件上限截断）→
   **整个会话回退追加序**（与现状逐字节一致，无回归）。
3. **parity 优先于截断保护**：切换后摘要位于历史最前，token 预算截断
   （`truncate_history` 从最旧丢起）可能先丢摘要 —— 这是 DB 路径既有
   行为；本批不做摘要钉住（那会重新引入分歧），在文档中显式记录。
4. **老会话不迁移**：P2-C 之前的压缩没有 op，守卫使这些会话保持追加序；
   不做懒生成/回填（`compaction.performed` 无法唯一反推 surface 位置）。
5. **前缀缓存一次性断点**：已压缩会话的首次请求历史字节变化（摘要前移），
   之后跨轮稳定；`prefix_stability` 只观测头部 system+tools，不覆盖此变化。

## 技术方案

### A. `backend/chat/surface_ops.py`：新增排序辅助

```python
def ordered_appended_events(events) -> Tuple[List[Any], bool]:
    """按 surface 顺序返回 message.appended 事件对象（含快路径）。

    - 快路径：没有任何 appended 事件携带 ``op == "replace"`` →
      原样返回 append 事件（输入 = seq 升序），``used_fold=False``；
    - 慢路径：``fold_surface(events)``；要求 appended 事件 seq 为正且
      唯一，建立 seq→event 映射；任一节点缺事件 → ``ValueError``；
      返回 surface 顺序的事件列表，``used_fold=True``。
    """
```

`fold_surface` 本身不排序（依赖输入 seq 升序，生产仓储已保证）；本函数
不改变其语义，只做「折叠结果 → 原始事件对象」的映射与守卫。

### B. `backend/chat/event_projection.py`：分层

1. **排除集合**（现有逻辑不变）：`compaction.performed.deleted_ids` +
   `message.deleted.id`；
2. **排序**：`surface_fold=True` 时调用
   `_surface_ordered_events(events)`（内部先跑完整性守卫
   `_assert_surface_complete`，再 `ordered_appended_events`）；
   任何 `ValueError`/异常 → warning + 回退 append 序（append 事件按输入
   顺序，即现状）；`surface_fold=False` 直接走 append 序；
3. **渲染**（现有规则不变）：在排序后的 appended 事件上
   - 过滤排除 id / `compacted_at` 非空；
   - 在**该顺序**上从后往前找最后一条活跃 `topic_separator`，切片；
   - 角色白名单 / `tool_calls` 跳过 / 空内容跳过 / 连续 user 去重。

`_assert_surface_complete(events)`：
- 建立 `continuation_id → appended event`、`seq → id` 映射；
- 对每个 `compaction.performed`：`deleted_ids` 非空 → continuation 必须
  存在且 `surface_op.op == "replace"`；`shadowed_seqs` 全部可映射且 id
  集合 == deleted_ids，否则 `ValueError`（触发回退）。

### C. 装配层与调用点

- `history_context.build_request_messages_from_events(..., surface_fold=True)`
  透传给 `events_to_history`；装配/截断/尾部注入零改动。
- `legacy_routes` 事件投影调用处读取 env 开关传入
  （`os.environ.get("SAGE_EVENT_PROJECTION_SURFACE_FOLD", "1")` 解析为
  bool；`"0"/"false"/"off"/"no"` 为关闭）。

## 涉及文件

- Modify `backend/chat/surface_ops.py`（新辅助 + `__all__`）
- Modify `backend/chat/event_projection.py`（分层 + 守卫 + 开关）
- Modify `backend/chat/history_context.py`（透传参数）
- Modify `backend/api/legacy_routes.py`（env 开关）
- Modify `backend/tests/unit/test_event_projection.py`（压缩用例改为生产
  时间戳与新期望）
- New `backend/tests/unit/chat/test_event_projection_surface.py`
- Modify `backend/tests/integration/test_chat_auto_compaction.py`（两次压缩 +
  投影/表 parity）
- Perf 复核 `backend/tests/perf/test_session_projection_budget.py`、
  `test_d1c_extended_budgets.py`
- Docs `docs/technical/185-context-management-optimization.md` §8.15

## 实施步骤

### 任务 1：surface 排序辅助（TDD）

- [x] 先写单测：纯 append 快路径（used_fold=False、顺序不变）；单次
      replace（续接插到遮蔽位置）；两次 replace（start_seq>end_seq）；
      端点缺失/重复 seq/缺 seq → ValueError；JSON 字符串 op
- [x] 实现 `ordered_appended_events`
- [x] commit

### 任务 2：投影分层 + 完整性守卫（TDD）

- [x] 先写 `test_event_projection_surface.py`：单次压缩投影 == DB 投影且
      续接在前；两次压缩链；旧会话无 op 回退（快照与旧行为一致）；
      混合日志回退；compaction 缺 continuation / shadowed 不一致回退；
      `drop_excluded` 删端点回退；`message.deleted` 与 surface 交互；
      separator 在 surface 顺序切片（含被遮蔽 separator）；开关关闭时与
      旧行为逐字节一致
- [x] 实现 `event_projection` 分层与守卫
- [x] 改写 `test_event_projection.py` 压缩用例：续接 `created_at =
      tail.created_at - 1`，期望 `[续接, 尾部]`；保留 `_assert_parity`
- [x] commit

### 任务 3：装配透传 + 生产接线（TDD）

- [x] `build_request_messages_from_events(surface_fold=...)` 透传
- [x] legacy_routes env 开关
- [x] 集成测试：真实自动压缩后 `events_to_history == db_rows_to_history`，
      且续接在保留尾之前；同会话连续两次压缩：第二次
      `start_seq > end_seq`、投影顺序正确
- [x] 请求装配级 parity：`build_request_messages_from_events` 与
      `build_request_messages` 输出一致
- [x] commit

### 任务 4：门禁 + 文档 + 收尾

- [x] ruff / py38 扫描 / 架构棘轮（legacy_routes 基线 → 3553）
- [x] perf 复核（投影预算 8 例通过）
- [x] 宽口径回归（`-k projection|event|compaction|history` 1054 passed）
- [x] 技术文档 §8.15；计划勾选
- [ ] PR（main）→ CI 绿 → 合并；win7 cherry-pick + py38 回归 + PR 合并
- [ ] 归档计划删除（双分支 docs PR）+ worktree/分支清理 + 记忆更新

## 测试计划

- 单元：surface 排序辅助；投影 fold/回退矩阵；开关关闭快照。
- 集成：真实 `/chat/stream` 自动压缩后事件/表投影 parity；两次压缩。
- 回归：`test_event_projection`、`test_surface_*`、`test_session_history_retention`、
  `test_session_event_backfill`、`test_llm_replay_projection_e2e`、
  perf 投影预算。

## 风险评估与依赖

- **截断语义**：摘要前移后可能被预算截断先丢（与 DB 路径一致）；显式
  接受并写入文档。
- **回退覆盖面**：守卫 all-or-nothing；任何异常只影响顺序（回到现状），
  不影响内容过滤。
- **缓存**：已压缩会话一次性前缀断点，之后稳定；不可归因（prefix_stability
  只观测头部）。
- **依赖**：P2-C surface_ops / 事件双写 / parity 测试均已就绪；无新依赖。
- **双分支**：改动纯 Python 标准库 + 既有 typing 风格（py38 兼容）；
  win7 文档编号在 cherry-pick 时按 win7 当前章节核对。
