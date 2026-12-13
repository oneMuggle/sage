# 上下文管理 P1-13：记忆分层预算（2026-12-06）

## 背景与目标

`MemoryManager.get_context_with_hits` 目前只为 episodic/semantic 设置每类条数
上限（预算 → 条数）+ 单条 preview 字符数；用户画像/项目画像快照不受预算约束，
各层之间也没有总量扣减——某一层（尤其画像或 working 上下文）可能吃掉整个记忆
额度，其他层静默饥饿。

对标 minimax 的分层记忆预算（hot MEMORY.md / summary index / tail / topic
metadata / daily digest 各有硬上限），本批次为 sage 定义五层预算：

| 层 | 内容 | 预算占比 |
|---|---|---|
| profile | 用户画像 + 项目画像快照（共用） | 20% |
| working | 当前对话最近消息 | 35% |
| summary | 会话摘要 | 15% |
| episodic | 相关经历 | 15% |
| semantic | 相关知识 | 15% |

渲染时逐层扣减：超预算的层用前缀截断 + 显式标记，绝不侵占其他层的额度。
未提供 `memory_budget_tokens`（旧调用方/无窗口）时行为完全不变。

## 涉及文件

- `backend/chat/memory_layers.py` — 新增：`LAYER_SHARES`、`layer_token_budgets`、
  `fit_text_to_tokens`、`MemoryLayerBudget`（纯函数/纯状态，无 I/O）
- `backend/memory/manager.py` — `get_context_with_hits` 接入分层预算
- `backend/tests/unit/chat/test_memory_layers.py` — 纯逻辑单测
- `backend/tests/unit/test_memory_budget_wiring.py` — manager 集成用例
- `docs/technical/185-context-management-optimization.md` — §8.4
- `architecture-baseline.json` — 按实际行数更新（manager 在基线内）

## 技术方案

- `layer_token_budgets(total)`：按占比切分，舍入余数并入 working（对话尾部最需要弹性）。
- `fit_text_to_tokens(text, budget, marker)`：预算内原样返回；超预算二分最长前缀
  + 标记（标记自身计入预算）。
- `MemoryLayerBudget.fit(layer, text)`：取该层剩余额度、截断、累加已用；
  `exhausted(layer)` 供循环提前退出。
- manager 改动点（仅当预算 > 0）：画像快照（profile）、working 每条、
  summary、episodic/semantic 每条都经过 `fit`；空结果跳过；hits 预览取实际
  注入文本前 100/800 字符。`cap_hit` 提示与信任前缀逻辑不变。

## 实施步骤

- [x] 步骤 1：创建 worktree `feat/context-mgmt-p1-13-memory-layers`
- [x] 步骤 2：新增 `memory_layers.py`（占比/预算/截断/分层账本）
- [x] 步骤 3：manager 接入（五层逐层扣减，无预算保持旧行为）
- [x] 步骤 4：纯逻辑 + manager 集成单测（含评审修复后的裸标记/预览同源/画像省略用例）
- [x] 步骤 5：docs §8.4 + 棘轮基线（manager.py 1571）
- [x] 步骤 6：定向测试 + ruff + py38 + 架构检查
- [ ] 步骤 7：review（两轮，0 CRITICAL/HIGH）→ commit → push → PR → CI
- [ ] 步骤 8：合并后 cherry-pick 到 release/win7

## 风险

| 风险 | 缓解 |
|---|---|
| 预算过小导致画像被截断/丢弃 | 显式标记；profile 仍最先注入，优先级最高 |
| 行为变化（有预算时总量下降） | 这正是目标；无预算路径完全不变，既有测试守护 |
| manager 基线增长 | 按协议更新该条目行数 |
