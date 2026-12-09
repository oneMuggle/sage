# 上下文管理 P1-B 批次：溢出治理与工具结果经济学

> 对标来源：第三轮 8 项目复盘的 P1 建议中"溢出收缩阶梯 + 字节相同重发拒绝（opencode/openclaw）"与"工具结果聚合预算（openclaw）"。P0/P1-A 已双分支合并。

## 1. 背景与目标

P1-A 解决了压缩产物准入与失败治理。P1-B 聚焦"溢出路径的止损与工具结果的聚合经济学"：

1. **溢出急救阶梯**：`first_aid_compact` 目前两档（保留 6 → 2 条）；对标 opencode 的 85/70/50/35% 渐进收缩，扩展为三档（6 → 2 → 0），在动用溢出恢复（激进剪枝 + shadow）前把机械截断梯度用尽。
2. **相同 payload 重发拒绝**：provider 报 CONTEXT_OVERFLOW 后，若急救/恢复没有改变请求 payload（digest 相同），重试必然复现同一错误——记录 digest 并直接终止，避免无意义付费重试（opencode `payload-too-large` 语义；openclaw `provider-prompt-state` 字节相同拒绝）。
3. **工具结果 run 预算按窗口派生**：当前 run 级工具结果总预算固定 512,000 字符（`SAGE_TOOL_RESULT_RUN_BUDGET_CHARS`），小窗口模型上远超窗口对应体量、大窗口上又偏保守。改为窗口派生：总工具结果 ≤ 窗口 token 的 50%（按 3.5 chars/token 估算，封顶 512,000），env 显式覆盖优先（0 保留"全部截断"旧语义）。

**目标**：溢出时先穷尽确定性止损再升级到破坏性恢复；不再出现字节相同的盲目重试；工具结果的累计占用与窗口规模匹配。

**非目标**：不改 provider 错误分类；不做 cache clock/warmer、通用增量公告、memory flush、工具按需披露（留后续批次）；不改 schema。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 修改 | `backend/core/legacy/context_first_aid.py` | `FIRST_AID_KEEP_RECENT_LADDER` + `first_aid_keep_recent()` |
| 修改 | `backend/chat/overflow_recovery.py` | `request_digest(messages, tools)` 纯函数 |
| 修改 | `backend/chat/tool_result_cap.py` | `DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS` + `resolve_tool_result_run_budget_chars(window)` |
| 修改 | `backend/core/legacy/agent.py` | 三档急救、digest 守卫、run 预算接线 |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档 §8.9 |
| 测试 | `test_first_aid_ladder.py`（新）、扩展 `test_overflow_recovery_v2.py`、`test_tool_result_cap.py`、`test_agent_run_loop.py`（新用例或小改动） | 见 §5 |

## 3. 技术方案

### 3.1 急救阶梯（context_first_aid）

- `FIRST_AID_KEEP_RECENT_LADDER = (6, 2, 0)`；`first_aid_keep_recent(attempt)`：attempt 从 1 起，超出阶梯取最后一档（0 = 除最后一条外全部可截断）。
- `agent.py` 的 `_MAX_FIRST_AID_ATTEMPTS` 改为 `len(FIRST_AID_KEEP_RECENT_LADDER)`（3），循环用 `first_aid_keep_recent(_first_aid_attempts)` 取档。
- `first_aid_compact` 签名与语义不变（纯确定性截断，绝不增删消息）。

### 3.2 相同 payload 重发拒绝（overflow_recovery + agent）

- `request_digest(messages, tools=None) -> str`：sha256 of `json.dumps({"messages": messages, "tools": tools or []}, sort_keys=True, ensure_ascii=False, default=str)`。纯函数、content-free 用途（只用于比较，不落库/不日志内容）。
- `agent.py` 内层 `while True:` 顶部记录 `_attempt_digest`；急救与溢出恢复分支在 `continue` 前重算 digest：
  - 相同 → `logger.warning` + `raise`（保留原 CONTEXT_OVERFLOW 错误面），不再盲目重试；
  - 不同 → 照常 `continue`。
- 不改变重试次数上限；只在"重试必然相同"时提前止损。

### 3.3 工具结果 run 预算窗口派生（tool_result_cap）

- 常量：`DEFAULT_TOOL_RESULT_RUN_BUDGET_CHARS = 512_000`、`_RUN_BUDGET_WINDOW_TOKEN_RATIO = 0.5`、`_CHARS_PER_TOKEN_FOR_BUDGET = 3.5`。
- `resolve_tool_result_run_budget_chars(context_window=None) -> int`：
  - env `SAGE_TOOL_RESULT_RUN_BUDGET_CHARS` 存在且可解析为 ≥0 → 直接返回（保留旧覆盖语义，0=零预算）；
  - 窗口已知 → `max(1, min(512_000, int(window * 0.5 * 3.5)))`；
  - 窗口未知 → 512_000。
- `agent.py` 的 `remaining_budget` 初始化改为调用该函数（传入 `self.llm_config.context_window`，动态覆盖后生效）。

## 4. 实施步骤

- [ ] 步骤 1：急救阶梯（常量 + `first_aid_keep_recent` + agent 接线）+ 测试。
- [ ] 步骤 2：`request_digest` + digest 守卫接线 + 测试（相同/不同 payload 分支）。
- [ ] 步骤 3：run 预算窗口派生 + 接线 + 测试。
- [ ] 步骤 4：定向回归（unit/chat 溢出相关 + test_agent_run_loop + integration）+ ruff + 架构棘轮。
- [ ] 步骤 5：技术文档 §8.9 + 计划勾选；PR main + win7 cherry-pick；CI 绿后合并。

## 5. 测试计划

| 文件 | 要点 |
|---|---|
| `test_first_aid_ladder.py` | 阶梯 1→6/2/0；越界取末档；`first_aid_compact` 在 keep_recent=0 时除末条外全截断且工具配对不变 |
| `test_overflow_recovery_v2.py`（扩展） | `request_digest` 对消息/工具变化敏感、对字典序不敏感；相同消息 digest 稳定 |
| `test_agent_run_loop.py`（扩展） | 溢出时急救后 payload 未变 → 不重试（LLMError 直接上抛）；急救后变化 → 继续重试 |
| `test_tool_result_cap.py`（扩展） | env 覆盖优先；窗口派生值（128k→224k、32k→56k、1M→封顶 512k）；窗口未知默认 512k；非法 env 回退 |
| `test_agent_run_loop.py` / 既有用例 | run 预算初始化走 resolver 后既有行为（env 未设、窗口未知）不变 |

## 6. 风险评估与依赖

- 急救第三档 keep_recent=0 会把除最后一条外的所有消息内容截断（工具 400 字符 / prose 头尾），比现状更激进；仅在已有两次急救仍溢出的极端场景触发，且有溢出恢复兜底。消息条数与配对不变，结构安全。
- digest 守卫只比较"重试前 payload"，不改变任何正常重试；潜在误判仅当恢复恰好生成相同字节（等价于没恢复），此时停止才是正确行为。
- run 预算收紧（128k 窗口 512k→224k chars）会提前触发工具结果截断；截断前仍先写 Spill 可回读，且 env 可覆盖回 512k。对超大窗口封顶 512k 保持内存安全。
- py38 兼容（json/hashlib/typing）；双分支：main 合并后 cherry-pick win7。
