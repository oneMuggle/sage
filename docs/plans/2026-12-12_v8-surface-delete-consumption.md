# v8 补丁：surface 折叠消费 message.deleted（rewind/重新生成 parity 修复）

> v8 surface shadowing 的收尾修复。解决"回答版本切换 / 重新生成后，
> 下一轮压缩的 replace op 因死节点不连续而无法生成 → 投影回退追加序 →
> 与 messages 表排序分歧"的问题。

## 背景与根因

调研（内存复现）确认：

- 重新生成 / 版本切换都会**物理删除**旧回答行并写 `message.deleted`
  （`answer_version_repo._archive_rows`，reason=answer_version_archive）；
  版本切换随后以旧 `created_at` 恢复目标版本（`activate`）。
- `surface_ops.fold_surface` **只处理 `message.appended`**，不消费
  `message.deleted` —— 已物理删除的节点仍占据 surface。
- 下一轮压缩时 `build_replace_op(events, prefix_ids)` 要求 id 在 surface
  上**连续**；死节点夹在中间 → 返回 None → 续接事件无 replace op →
  投影完整性守卫失败 → **整个会话回退追加序**。
- 复现时序：`u1,a0,a1` → 重新生成（archive a0,a1）→ `r0` → 切回版本
  （archive r0、恢复 a0',a1'）→ `x2` → 压缩 `[u1,a0',a1']` 保留 `x2`：
  surface 为 `[u1,a0(死),a1(死),r0(死),a0',a1',x2]`，前缀位置 `[0,4,5]`
  不连续 → op=None → 投影 `[x2,c]`，DB `[c,x2]`。

普通"重新生成 + 后续压缩"（无 activate）同样中招：`[u1, r0]` 被死节点
`a0,a1` 隔开。现有测试只覆盖简单时序（activate 后立即断言 DB 行），
掩盖了该分歧。

## 技术方案（根治：surface 剔除已删节点）

### A. `backend/chat/surface_ops.py`：fold 消费 `message.deleted`

- 新增 `EVENT_MESSAGE_DELETED = "message.deleted"`。
- `fold_surface` 维护 `id -> seq` 映射（append 与 replace 续接节点都登记
  payload.id）；遇到 `message.deleted`：
  - `seq = id_to_seq.pop(id, None)`；若该 seq 仍在 `nodes` 中则移除。
  - 已被 replace 遮蔽的节点（不在 nodes）→ no-op。
- `shadowed` 语义不变（只记录 replace 覆盖的 seq，数据删除不计入）。
- `active_message_ids` / `build_replace_op` 自动受益：连续性判断不再被
  死节点打断。
- 兼容性：不含 `message.deleted` 的事件流行为逐字节不变；`compaction.
  performed.deleted_ids` **不**参与剔除（它们由紧随其后的 replace 遮蔽，
  提前删除会让 replace 端点缺失）。

### B. `backend/data/session_repo.replace_prefix_with_continuation`：查询纳入删除事件

- surface_op 计算前的查询从
  `WHERE type = 'message.appended'` 改为
  `WHERE type IN ('message.appended', 'message.deleted')`（同一事务、
  ORDER BY seq ASC）；`build_replace_op` 现在能看到归档删除，前缀连续性
  恢复。

### C. 不做的事

- `answer_version_repo.activate` **不需要**写 restore op / 改 created_at：
  fold 剔除死节点后，surface 顺序与 DB 天然一致（恢复行按快照顺序 append，
  死节点被剔除）。
- 不做旧数据回填：历史会话的旧 op 在重放时若因剔除而端点缺失，
  `ordered_appended_events` 抛错 → 整会话回退追加序（安全降级，与现状
  一致）；正常场景（op 端点均为活跃节点）不受影响。
- 投影完整性守卫不变（它只校验 compaction 的 replace op 与 deleted_ids
  的一致性；restore 场景无需 op）。

## 涉及文件

- Modify `backend/chat/surface_ops.py`（fold 消费 deletes + 导出常量）
- Modify `backend/data/session_repo.py`（surface 查询纳入 deletes）
- Modify `backend/tests/unit/chat/test_surface_ops.py`（fold/删除/连续性用例）
- Modify `backend/tests/unit/chat/test_surface_fold_parity.py`（对拍模型扩展 deletes）
- New `backend/tests/unit/chat/test_rewind_surface_parity.py`（rewind /
  重新生成 + 后续压缩的投影/表 parity）
- Docs `docs/technical/185-context-management-optimization.md` §8.17

## 实施步骤

### 任务 1：fold 消费 message.deleted（TDD）

- [x] 先写单测：append+delete 后 nodes 剔除；delete 已遮蔽节点 no-op；
      `build_replace_op` 在死节点被剔除后对跨死节点前缀返回有效 op；
      无 delete 事件行为逐字节不变；replace 续接节点随后被 delete 可移除
- [x] 实现 `fold_surface` 变更
- [x] commit

### 任务 2：session_repo 查询纳入删除事件（TDD）

- [x] 先写用例：archive_turn 后 `replace_prefix_with_continuation`
      为跨死节点的压缩前缀写入有效 replace op（改造前为 None）
- [x] 修改查询
- [x] commit

### 任务 3：rewind / 重新生成 parity 测试

- [x] 新增 `test_rewind_surface_parity.py`：
      - 重新生成（archive_turn）→ 新回答 → 压缩前缀含锚点+新回答 →
        `events_to_history == db_rows_to_history`
      - 版本切换（archive + activate 恢复旧行）→ 追加 → 压缩 →
        parity 且续接位于保留尾之前
      - 多次版本切换（A→B→A）后压缩仍 parity
      - op 无法构建（compacted 行不在 surface）→ 回退普通 append 不抛错
- [x] commit

### 任务 4：门禁 + 文档 + 收尾

- [x] ruff / py38 扫描 / 架构棘轮
- [x] 宽口径回归（`-k surface|projection|answer_version|compaction|history` 552 passed）
- [x] 技术文档 §8.17；计划勾选
- [ ] PR（main）→ CI 绿 → 合并；win7 cherry-pick + py38 回归 + PR 合并
- [ ] 归档计划删除（双分支 docs PR）+ worktree/分支清理 + 记忆更新

## 测试计划

- 单元：fold/删除矩阵、连续性、parity 模型扩展、rewind/regen parity。
- 回归：`test_surface_ops`、`test_surface_fold_parity`、
  `test_event_projection*`、`test_answer_versions`、
  `test_answer_version_repo`、`test_chat_auto_compaction`、
  `test_llm_replay_projection_e2e`、perf 投影预算。

## 风险评估与依赖

- **旧事件兼容**：无 deletes 的事件流零变化；旧会话若因剔除导致 op 端点
  缺失 → 回退追加序（安全）；不声称旧数据全部修复。
- **并发**：surface 查询与写入仍在同一事务/cursor；极端并发下 op 端点
  失效时 build_replace_op 仍返回 None（回退），不劣于现状。
- **语义**：delete 只从 surface 剔除、不影响投影的 excluded 过滤
  （`message.deleted` 仍在 excluded_ids 中，双保险）。
- **依赖**：P2-C/v8 surface 实现与测试已就绪；无新依赖。
