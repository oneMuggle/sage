# 上下文管理 P2-C 批次：Surface 账本第一步（压缩 replace 元数据 + 折叠对拍）

> 对标来源：deepseek-harness 的 surface shadowing（append-only 事件日志 + `surface_op: replace(start_seq,end_seq)` 折叠）。P0–P2-B 已双分支合并；本批为 v8 主线第一步（观测版）。

## 1. 背景与目标

sage 的 `session_events.surface_op` 列自 SE1 起预留但从未写入：压缩通过
`compaction.performed.deleted_ids` + `message.deleted` + `compacted_at` 旁路
折叠，事件日志本身无法独立回答"模型此刻看到哪些消息"。本批落地 v8 的
第一步（**不改变现有投影行为**）：

1. **压缩 replace 元数据**：`replace_prefix_with_continuation` 在写续接行
   `message.appended` 事件时，附带
   `surface_op = {op: "replace", start_seq, end_seq, shadowed_seqs,
   shadowed_token_count}`——按当前 surface（含既有 replace）定位被遮蔽的
   连续节点；身份/连续性校验失败则省略（best-effort，绝不阻断压缩）。
2. **确定性 fold 与对拍**：新模块 `surface_ops.py` 提供 `fold_surface`
   （append/replace 折叠出当前 surface）、`active_message_ids`、
   `build_replace_op`；单元测试验证 fold 结果与现有投影的活跃 id 集合
   完全一致（parity）。

**非目标**：不改变 `event_projection.events_to_history` 的消费逻辑；不做
fork/rewind、投影 checkpoint cache；不改 schema。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 新增 | `backend/chat/surface_ops.py` | `fold_surface` / `active_message_ids` / `build_replace_op` |
| 修改 | `backend/data/session_repo.py` | 续接事件写入 `surface_op`（事务内查询事件、best-effort） |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档 §8.12 |
| 测试 | `test_surface_ops.py`（新）、`test_surface_fold_parity.py`（新）、扩展 `integration/test_chat_auto_compaction.py` | 见 §5 |

## 3. 技术方案

### 3.1 surface_ops（纯函数）

- `fold_surface(events) -> SurfaceFold(nodes, shadowed, replacements)`：
  - 只处理 `message.appended`；`surface_op` 为 dict（兼容 JSON 字符串）；
  - `append` / 缺省 → 追加节点；
  - `replace` → 按 **位置** 查找 start/end（不假设 seq 数值单调），拼接为
    单节点；`shadowed_seqs` 与实切片不一致或端点缺失 → `ValueError`
    （调用方捕获，降级为不折叠该事件）；
- `active_message_ids(events)`：fold 后按 seq → payload.id 映射输出活跃 id 序列；
- `build_replace_op(events, deleted_ids)`：
  - 用 fold 得到当前 surface；deleted_ids 全部在其中、且位置连续，才返回 op；
  - 任一 id 不在 surface（旧压缩已遮蔽）或不连续（中间夹着未删除节点）
    → `None`（降级为不写 surface_op）；
  - `shadowed_token_count` 用事件 payload 的 role+content 估算（content-free
    仅数量）。

### 3.2 持久化接线（session_repo）

- `replace_prefix_with_continuation` 事务内、写 compaction.performed 之前：
  查询该会话 `type='message.appended'` 事件（seq 升序），构造轻量 dict 列表，
  惰性导入 `build_replace_op` 计算 op；异常只 warning；
- 续接行的 `_append_session_event(... surface_op=op)`；op 为 None 时行为与现状完全一致。

## 4. 实施步骤

- [ ] 步骤 1：`surface_ops`（fold / active ids / build op）+ 单元测试。
- [ ] 步骤 2：fold 与现有投影的活跃 id 对拍测试（双压缩 + 交错追加）。
- [ ] 步骤 3：`session_repo` 接线 + 集成测试（续接事件携带 replace op 且 shadowed 覆盖 deleted_ids）。
- [ ] 步骤 4：定向回归 + ruff + 架构棘轮。
- [ ] 步骤 5：技术文档 §8.12 + 计划勾选；PR main + win7；CI 绿后合并。

## 5. 测试计划

| 文件 | 要点 |
|---|---|
| `test_surface_ops.py` | append 折叠；单次 replace 遮蔽区间；连续两次 replace；端点缺失/shadowed 不一致抛错；build op 连续/不连续/未知 id；token 计数 > 0 |
| `test_surface_fold_parity.py` | 合成事件日志（两次压缩、其间交错追加）→ fold 活跃 id == 现有投影语义（排除 deleted_ids/compacted_at）的活跃 id |
| `integration/test_chat_auto_compaction.py`（扩展） | 自动压缩后：续接事件 `surface_op.op == "replace"`、`shadowed_seqs` 非空且其 id 集合 == compaction.performed.deleted_ids |

## 6. 风险评估与依赖

- 观测版：投影不读 surface_op，行为不变；op 计算失败仅省略字段。
- fold 校验严格（端点/覆盖不一致抛错），但生产路径只调用 `build_replace_op` 且异常吞掉。
- 事务内事件查询增加一次全量 append 事件扫描——压缩频率低（分钟级），可接受。
- py38 兼容；双分支：main 合并后 cherry-pick win7。
