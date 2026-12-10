# 大窗口（512K / 1M）上下文压缩阈值优化方案

> 状态：实施中
> 日期：2026-12-10
> 分支：`feat/large-window-compact-threshold`（main），合并后 cherry-pick 到 release/win7

## 1. 背景与目标

### 1.1 背景

sage 的压缩触发线由 `backend/chat/context_budget_model.py` 统一派生：

```
阈值 = 窗口 − min(max_tokens, 21,000) − 13,000 缓冲 − 工具 schema 开销
```

固定预留（21K 输出 + 13K 缓冲）在 128K/200K 窗口下约占 17%~26%，行为合理；
但在 512K / 1M 窗口下只占 3.4%~6.6%，导致：

1. **触发线过晚**：512K 约 90%~97%、1M 约 95%~97% 才压缩，余量不足；
2. **输出预留封顶有溢出风险**：`min(max_tokens, 21K)` 只覆盖到 `21K + 13K = 34K`
   的输出配置；`max_tokens > 34K`（大窗口模型常见 64K/128K）时，
   阈值线 + max_tokens 会超过物理窗口，请求撞 400 只能靠事后"溢出急救"兜底；
3. **保留区被封顶 20K**：`MAX_KEEP_RECENT_TOKENS = 20,000` 让 512K/1M 会话
   一次压缩从 ~950K 收缩到「600 字摘要 + 20K 近期 token」，收缩过于剧烈；
4. **显式阈值语义有坑**：设置页 `compact_threshold_tokens`（UI 默认展示 6000）
   一旦保存就全局盖掉窗口派生；且 env/settings 为 `0` 时会被当作阈值 0，
   `should_compact` 恒真（≥12 条消息后每轮都压缩），不是"自动"语义。

### 1.2 目标

- 512K / 1M 窗口的压缩触发线不晚于窗口的 **90%**（保留 ≥10% 安全余量）；
- `max_tokens > 34K` 时按实际值预留输出，消除阈值线 + max_tokens 溢出；
- 保留区随窗口温和放大（512K ≈ 24K、1M ≈ 47K），小窗口行为不变；
- `compact_threshold_tokens` / `SAGE_COMPACT_THRESHOLD` 的 `0` 语义改为
  "自动（按窗口派生）"；
- **≤200K 窗口的默认配置行为零变化**（含全部现有黄金值测试）。

### 1.3 非目标

- 不启用 provider 原生压缩（`MODEL_NATIVE_COMPACTION` 保持空表）；
- 不改 token 估算器、不改进阶式压缩层顺序、不改 rapid-refill 守卫；
- 不做静态窗口表的大规模补充（目录表/手动钉值已能覆盖自定义端点）。

## 2. 技术方案

### 2.1 触发线（推荐：混合线 = 绝对余量公式 ∧ 90% 比例上限）

```
buffer            = 13,000                                  # 不变
output_reserve    = max_tokens ≤ 34K ? min(max_tokens, 21K)
                                     : min(max_tokens, window − 13K)
raw_line          = window − output_reserve − buffer
trigger_line      = min(raw_line, int(window × 0.90))       # 新增比例上限
compact_threshold = max(0, trigger_line − tools_tokens)
```

- `resolve_output_reserve(max_output_tokens, context_window=None)` 增加窗口参数；
  仅当 `max_tokens > MAX_OUTPUT_RESERVE + BUFFER_TOKENS (=34K)` 时按实际值预留
  （最多扣到 `窗口 − 13K` 缓冲），**≤34K 的现有配置完全不变**（21K 预留 +
  13K 缓冲共同构成 34K 输出余量，本身就是安全的）；任意合规配置满足
  `阈值 + max_tokens ≤ 窗口`；
- 比例上限常量 `MAX_COMPACT_TRIGGER_RATIO = 0.90`，支持
  `SAGE_COMPACT_TRIGGER_RATIO` 环境变量覆盖（运维调参用，缺省不设）；
- 上限同时作用于 `derive_run_budget`（运行期机械压缩线）与
  `derive_compact_threshold`（回合间摘要线），保证两线同源不漂移；
- 显式 `SAGE_RUN_CTX_BUDGET_TOKENS` / `SAGE_COMPACT_THRESHOLD` 仍最高优先，
  不施加比例上限（用户显式意图优先，文档注明可能超窗口）。

### 2.2 保留区

```
retain_cap  = max(20,000, threshold // 20)     # 原为固定 20,000
retain      = clamp(threshold // 5, [min(2K, threshold//3), retain_cap])
```

- 128K（阈值 ≈80K）→ 保留 16K，不变；
- 200K（阈值 ≈180K）→ cap = max(20K, 9K) = 20K，不变；
- 512K（阈值 ≈472K）→ 保留 ≈23.6K；
- 1M（阈值 ≈944K）→ 保留 ≈47.2K；
- `SAGE_COMPACT_KEEP_RECENT_TOKENS` 仍可显式覆盖。

### 2.3 显式阈值语义（`0` = 自动）

- `compact_threshold_tokens`（settings KV）与 `SAGE_COMPACT_THRESHOLD`（env）
  的值 `<= 0` 一律视为未设置，回退窗口派生；
- 修复现有隐患：当前 env="0" 会返回 0，`should_compact` 恒真；
- 前端设置项默认值 6000 → **0**、最小值 1000 → 0，描述改为
  "0 = 自动（按模型窗口派生）"；
- 显式阈值 > `window × 0.9` 时打一次 warning（不阻断，提醒可能溢出）。

### 2.4 新旧数值对照（max_tokens ≤ 34K、tools=0）

| 窗口 | 现状触发线 | 新触发线 | 变化 |
|---|---|---|---|
| 128K（131,072） | 113,976（87%） | 113,976（87%） | 不变 |
| 200K（204,800） | 183,608（89.7%） | 183,608（<90% 上限） | max_tokens 8K 时不变；4K 时提前 ≈3.4K |
| 512K（524,288） | 507,192（96.7%） | 471,859（90.0%） | 提前 ≈35K |
| 1M（1,048,576） | 1,031,480（98.4%） | 943,718（90.0%） | 提前 ≈88K |

`max_tokens = 64K` 时：512K → 445,752（85.0%）−tools；1M → 943,718（90%）−tools。
`max_tokens = 128K` 时：1M → 904,504（86.3%）−tools（按实际预留）。

## 3. 涉及文件与模块

| 文件 | 改动 |
|---|---|
| `backend/chat/context_budget_model.py` | 核心公式：`resolve_output_reserve` 加窗口参数、`derive_run_budget`/`derive_compact_threshold` 加 90% 上限、`resolve_retain_tokens` 动态保留上限、新增常量 |
| `backend/chat/compaction.py` | `get_compact_threshold`/`default_compact_threshold`：值 ≤0 视为自动；显式阈值超窗口打 warning |
| `backend/core/legacy/context_first_aid.py` | 仅文档字符串同步（委托公式） |
| `backend/core/legacy/agent.py` | 预期无代码改动（`run_ctx_budget_tokens` 委托同源）；核对 anchored 分支 `gate_budget = budget + BUFFER_TOKENS` 在比例上限生效后仍自洽 |
| `src/entities/setting/settingsRegistry.ts` | `compact_threshold_tokens` 默认 6000→0、min 1000→0、描述更新 |
| `backend/tests/unit/chat/test_context_budget_model.py` | 新增 512K/1M/>34K 输出/保留区用例；现有黄金值断言应全部保持 |
| `backend/tests/unit/chat/test_compaction.py` | 新增 env/settings=0 → 自动 用例 |
| `docs/technical/185-context-management-optimization.md` | 更新阈值公式与语义 |

## 4. 实施步骤

- [x] 步骤 1：`context_budget_model.py` 公式改造 + 单元测试
      （黄金值矩阵：128K/200K 不变；512K/1M 新值；max_tokens 34K/64K/128K）
- [x] 步骤 2：`compaction.py` 显式阈值 `0=自动` 语义 + 超窗 warning + 测试
      （阈值解析拆出 `backend/chat/compaction_threshold.py`，保持架构棘轮）
- [x] 步骤 3：前端设置项默认值/最小值/描述修改 + 设置页测试
- [x] 步骤 4：回归验证——`pytest` 预算/压缩/急救/集成 7 文件 117 项全绿；
      前端 settings 5 文件 16 项全绿；`node scripts/architecture-check.mjs`
      通过（compaction.py 1029 < baseline 1085）
- [ ] 步骤 5：文档更新 §185 + 计划勾选；PR → main；合并后 cherry-pick 到
      release/win7（py38 兼容：仅用 typing 基础类型，无新语法）

## 4.1 实施记录

- 阈值解析拆分为 `backend/chat/compaction_threshold.py`（`compaction.py`
  再导出同名 API），避免超出架构棘轮基线（1085 行）。
- 旧测试 `test_effective_budget_caps_output_reserve` 更新为
  `test_effective_budget_reserves_actual_output_for_large_max_tokens`
  （21K 封顶是本次修复的缺陷，断言同步新语义）。
- 90% 上限作用于窗口派生线；显式 `SAGE_RUN_CTX_BUDGET_TOKENS` /
  `SAGE_COMPACT_THRESHOLD` 不施加上限（用户显式意图优先）。
- 审查修复：输出预留不再封顶 `window // 2`，改为最多扣到 `window − 13K`
  （200K+128K 等配置彻底消除溢出盲区）；告警上限改用
  `resolve_trigger_ratio_cap()`（跟随 env）；告警去重改 `lru_cache(256)`
  有界；`0=自动` 日志降为 debug；补充 `should_compact` 回归与
  非法比例 env 用例。

## 5. 风险评估与依赖

| 风险 | 等级 | 缓解 |
|---|---|---|
| 已保存 `compact_threshold_tokens=6000` 的用户仍被钉死 | 中 | 无法区分用户主动设置；保持显式优先，文档+设置页描述注明"0=自动"，建议清空该项 |
| `max_tokens>34K` 的 128K 用户压缩变早（仅这类配置） | 低 | 本就是对溢出风险的正确预留；溢出现象此前靠急救兜底，属于修 bug |
| 大窗口保留区变大 → 单次压缩回收变少 | 低 | 保留 ≈4.5% 窗口，压缩收益仍 >95%；且减少第二次压缩概率 |
| `env=0` 语义变化影响既有自动化 | 低 | 旧行为（每轮必压）本身是缺陷；CHANGELOG/文档注明 |
| 双分支漂移 | 低 | win7 只依赖共用纯函数，cherry-pick 后跑 py38 单测 |

依赖：无外部依赖；`SAGE_RUN_CTX_BUDGET_TOKENS` / `SAGE_COMPACT_THRESHOLD` /
`SAGE_COMPACT_KEEP_RECENT_TOKENS` 三个既有 env 可作临时回退/灰度。

## 6. 过渡期临时配置（不改代码即可生效）

512K/1M 用户当前可先手工对齐：

```bash
# 两条压缩线一起对齐到期望绝对阈值（如 1M 窗口压到 80%）
export SAGE_RUN_CTX_BUDGET_TOKENS=800000
# 保留区不再被 20K 封顶
export SAGE_COMPACT_KEEP_RECENT_TOKENS=60000
```

注意：设置页「上下文压缩阈值」一旦保存会盖掉窗口派生且优先级低于 env，
不要与 env 混设；`max_tokens` 应 ≤ `窗口 − 阈值 − 少量缓冲`。
