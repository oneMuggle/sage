# 会话 0129a189 P3 批次：降级注入历史会话 + readFileState 变更提示 + 工具结果上限 50KiB

> **For agentic workers:** 按任务顺序 TDD 实施（先写失败测试 → 最小实现 → 跑绿 → commit）。
> 步骤用 checkbox (`- [ ]`) 跟踪；每完成一项改为 `[x]`。

**Goal**：落地长尾 backlog 的三个可落选项——
（1）降级注入块纳入「相关历史会话」（`session_references` 已有但未进块，同题历史结论不可见）；
（2）`read_file` 同 key 重读但文件已变 → 结果 hint 标明「自上次读取后已修改」（读过才敢断言）；
（3）`DEFAULT_TOOL_RESULT_CAP_CHARS` 100 KiB → 50 KiB（对齐 hermes/opencode 50KB；超限
仍 spill 保底 + read_spill 可回读）。

**Architecture**：
- T1 `backend/orchestration/downgrade_context.py`：`build_downgrade_fact_block` 新增
  `_render_session_references(ctx.get("session_references"))` 小节（≤3 条：标题 / 会话 id /
  snippet；声明「仅线索，非事实来源；可用 session_read 查原文」）；纳入空输入判据。
- T2 `backend/tools/result_hints.py::read_page_hints` 新增 keyword-only `changed: bool = False`
  （合并 `[注意：该文件自上次读取后已修改，以上为最新内容。]` 到 hint）；`file_tool.py` 在
  `read_page_hints(...)` 调用传 `changed=_read_changed`（dedup 记录存在且本次未命中 stub ⇒
  文件已变；1 行，需压缩 1 行注释守 877 基线）。
- T3 `backend/chat/tool_result_cap.py`：`DEFAULT_TOOL_RESULT_CAP_CHARS = 51_200`（50 KiB）；
  更新注释与测试断言。

**Tech Stack**：Python（py3.8 兼容）、pytest、ruff、架构棘轮脚本。

**Spec**：本文件（前置 P0/P1/P2 已合并 main `92f487748` / win7 `1cfab65a3`；§256/§257/§258）。

## Global Constraints

- 后端 Python：`/home/fz/anaconda3/envs/sage-backend/bin/python -m pytest`。
- py3.8 兼容：`python scripts/check_py38_compat.py` 0 violations。
- 架构棘轮（`node scripts/architecture-check.mjs`）：`file_tool.py` 876/877（wc，slack 0——
  T2 新增行须等量压缩）；`downgrade_context.py` / `result_hints.py` / `tool_result_cap.py` 未基线（≤800）。
- Silent-exception 棘轮；ruff 全绿；fail-open；conventional commits。

---

## 背景（长尾 backlog）

- §256/§257/§258 后剩余：`session_search/session_read` 工具可查历史会话，但普通/降级会话不主动
  给线索（`SessionReferenceResolver` 结果只在 multi planner context 里）；`read_file` 的 P1-12
  dedup 只在「未变」时给 stub，「已变」时静默重读——模型难以察觉自己引用的是旧内容；工具结果
  单条默认帽 100 KiB 高于 hermes（100k 单条/200k 轮聚合→预览 1500）/opencode（50 KiB）口径。
- 对标：opencode `session-search.ts`（FTS 两段式）、ZCode `readFileState`（mtime/hash 状态）、
  hermes `tools/results.py`（50k/2000 行 + spillover）。

---

## 任务与文件结构

| # | 文件 | 责任 |
|---|---|---|
| T1 | `backend/orchestration/downgrade_context.py` (+tests) | 注入块新增「相关历史会话」 |
| T2 | `backend/tools/result_hints.py` + `backend/tools/file_tool.py` (+tests) | read 变更提示 |
| T3 | `backend/chat/tool_result_cap.py` (+tests) | 单条结果帽 50 KiB |

---

### Task 1: 降级注入块纳入「相关历史会话」

**Files:**
- Modify: `backend/orchestration/downgrade_context.py`
- Test: `backend/tests/unit/test_downgrade_context.py`

**Interfaces:**
```python
def _render_session_references(refs: Any) -> str
    # list[dict]（preflight_context["session_references"]）→
    # "- {title}（会话 {session_id}）：{snippet}"，最多 3 条；缺 title/sid 跳过；
    # 非 list → ""。
```
- `build_downgrade_fact_block`：`session_refs = _render_session_references(ctx.get("session_references"))`；
  非空 → 追加小节
  `### 相关历史会话（仅线索，非事实来源；可用 session_read 阅读原文）\n{session_refs}`；
  空输入判据加入 `session_refs`（仅历史会话也应注入）。

**测试**：
- 仅 `session_references`（标题/会话 id/snippet）→ 块含小节标题、标题、会话 id、snippet、`session_read`。
- 4 条 → 只渲染前 3 条；缺 snippet 只有标题行；非 dict 项跳过；`[]`/None → 不产出小节（与既有空输入 → "" 一致）。
- 既有测试（无 session_references）逐字节不受影响。

**验收**：`pytest backend/tests/unit/test_downgrade_context.py -q` 全绿。

---

### Task 2: read_file 变更提示（readFileState）

**Files:**
- Modify: `backend/tools/result_hints.py`（`read_page_hints(..., *, changed: bool = False)`）
- Modify: `backend/tools/file_tool.py`（`_read_changed` 判定 + 传参；压缩 1 行注释守 877）
- Test: `backend/tests/unit/test_result_hints.py`、`backend/tests/unit/test_file_tool.py`

**实现要点**：
- `read_page_hints`：`CHANGED_READ_HINT = "[注意：该文件自上次读取后已修改，以上为最新内容。]"`；
  `changed=True` 时把该提示并入 hint（与分页/截断提示拼接，空则仅变更提示；`next_offset` 逻辑不变）。
- `file_tool.py`：在 `read_page_hints(...)` 调用前 1 行：
  `_read_changed = not truncated and not via_reference and _read_dedup_enabled() and self._read_dedup.get(dedup_key) is not None`
  （dedup 记录存在且本次**未**返回 stub ⇒ 文件自上次读取后已变）；调用加 `, changed=_read_changed`；
  压缩相邻 2 行 BOM 注释为 1 行守基线。

**测试**：
- `result_hints`：`changed=True` + 中间页 → hint 同时含 offset 与「已修改」；`changed=True` + 末页 → 仅变更提示；
  `changed=False` 输出与既有完全一致。
- `file_tool`：读同一 path/offset/limit → 改写文件（mtime/size 变）→ 再读 → 返回新内容且
  `content["hint"]` 含「自上次读取后已修改」；未改写再读 → 仍返回 `deduped` stub 且无该提示。

**验收**：`pytest backend/tests/unit/test_result_hints.py backend/tests/unit/test_file_tool.py -q` 全绿。

---

### Task 3: 工具结果单条帽 100 KiB → 50 KiB

**Files:**
- Modify: `backend/chat/tool_result_cap.py`
- Test: `backend/tests/unit/chat/test_tool_result_cap.py`

**改动**：`DEFAULT_TOOL_RESULT_CAP_CHARS = 51_200`（50 KiB，对齐 hermes 50k/opencode 50 KiB 口径；
超限仍按 head70/tail30 截断并 spill 全文 → `read_spill` 可回读，不丢数据）；同步注释与
`test_tool_result_cap.py:57` 的等值断言（`102_400` → `51_200`；区间断言 10k–200k 仍通过）。

**验收**：`pytest backend/tests/unit/chat/test_tool_result_cap.py backend/tests/unit/test_agent_run_loop.py -q` 全绿。

---

## 实施步骤（跟踪）

- [x] T1 历史会话注入（`000ea096a`）
- [x] T2 read 变更提示（`43407cb1c`）
- [x] T3 结果帽 50KiB（`c1982e8e7`）
- [x] 全量门禁：目标/回归 191 passed；ruff / py38 / silent-exceptions / architecture-check（file_tool 876/877）全绿
- [x] 代码评审（python-reviewer）→ 修复 `2931b7a71` → push + PR + CI → 合并 + win7 同步 + 归档 §259

### 代码评审修复（2026-12-28）

- **H1** 历史会话引用包 `<subagent_result trust="untrusted_data">` 围栏（`_fence_untrusted`，同
  scout facts 约定）+ 字段空白/换行折叠为空格 + 单字段 ≤200 字截断（防伪造「必须遵守」小节）。
- **H2** 降级 `apply_downgrade_facts` 调用改传完整 `preflight_context`（去掉
  `preflight_has_output` 门控）——预检 None 时 `session_references`/事实账本仍注入；
  重试判据保留 `preflight_has_output`；补路由级集成测试（preflight None + SessionReference
  mock → 断言历史会话进入主上下文）。
- **M1** 坏条目先过滤后计数（原 `refs[:3]` 先切后过滤会被坏项吃配额）。
- **M2** `snippet == title`（resolver 语义）不重复渲染；title/snippet 限长。
- **M3** 文档/注释/测试辅助值同步 50 KiB：`docs/technical/185-…` 三处数字、`agent.py` 两处
  注释、`test_tool_result_cap._cap` 默认参数。
- **L1** 变更提示与分页提示以换行分隔 + truncated+changed 组合测试；**L2** 无 session_id
  不渲染空括号；**L3** 新 read 测试补 `SAGE_READ_DEDUP` 环境隔离、第三次重读断言与
  dedup 关闭用例；**L4** `_read_changed` 行内注释。

## 风险评估

- T1 纯增量 section，不改既有输出（无 refs 时逐字节不变）；refs 只是线索（声明非事实来源 + session_read）。
- T2 changed 判定仅在 dedup 开启且同 key 已登记时生效；未变 → stub 路径不变。
- T3 仅常量+测试：超限有 spill 兜底；已用 `SAGE_TOOL_RESULT_CAP_CHARS` 覆盖方不受影响。
