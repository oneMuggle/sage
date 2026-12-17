# 编辑感知验证证据账本（P2-V）实施计划

> 2026-12-17 · 第五轮对标（round5）批次 D · 双分支交付（main + release/win7）

## 背景与目标

第五轮对标「任务规划缺口 · P1 编辑感知验证证据账本（hermes
verification_evidence）」：

- 主 agent 修改代码文件后直接收尾时，没有「最后一次代码编辑之后是否有新鲜
  测试/校验证据」的检查（verify-on-stop）；
- 现有 `tdd_guard` 只覆盖编排 lane 的 TDD 顺序，主对话 run 无类似账本；
- 该闸门必须**仅针对代码编辑**（prose/文档修改不提醒），复用既有命令
  白名单（acceptance 探测的 pytest/tsc + tdd_guard 测试命令），且**一次
  提醒、绝不硬阻断**（对齐 P2-K todo 完成闸门）。

目标：

1. 新模块 `backend/chat/verification_evidence.py`：
   - `is_code_path(path)`（代码扩展名白名单；`.md/.txt/.rst/.docx/...` 等
     prose/文档不触发）；
   - `is_verification_command(command)`（复用 tdd_guard 测试命令识别 +
     acceptance 的 pytest/tsc/类型检查 token；支持 `cd x && pytest` 复合段）；
   - `VerificationEvidenceLedger`（按序记录编辑与验证运行，`needs_verification`
     = 有代码编辑且最后一次代码编辑之后没有 exit_code==0 的验证运行）；
   - `analyze_messages(messages)`（从 run 消息序列的 assistant tool_calls +
     tool 结果提取账本；不依赖具体执行路径，串行/并行一致）；
   - `build_verify_gate_reminder(ledger)`（受 `SAGE_VERIFY_ON_STOP` 门控，
     默认开；需求成立返回提醒文本）。
2. `SageAgent.run_loop` 收尾闸门（`if not response.tool_calls` 内，todo 闸门
   之后）：一次 system 提醒并继续一轮（每 run 至多一次，`_verify_gate_nudged`，
   `SAGE_VERIFY_ON_STOP=0` 关闭，异常 fail-open）。
3. 测试：单元（路径/命令分类、账本新鲜度、消息解析、提醒门控）+ run_loop
   集成（代码编辑触发一次提醒、prose 不触发、跑过通过的验证不触发、失败
   验证触发、env 关闭不触发、每 run 至多一次）。
4. 测试环保守：conftest 默认 `SAGE_VERIFY_ON_STOP=0`（同 plan_preflight 模式，
   新用例显式 setenv("1") 开启），避免存量 agent 测试行为漂移。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/chat/verification_evidence.py`（新） | 白名单/账本/消息解析/提醒门控 |
| `backend/core/legacy/agent.py` | run_loop 增 `_verify_gate_nudged` + 收尾闸门（todo 闸门后） |
| `backend/tests/conftest.py` | `os.environ.setdefault("SAGE_VERIFY_ON_STOP", "0")` |
| `backend/tests/unit/test_verification_evidence.py`（新） | 单元测试 |
| `backend/tests/unit/test_agent_run_loop_verify_gate.py`（新） | run_loop 集成测试 |
| 文档 | `docs/technical/228-verification-evidence.md`（win7 §228）+ README 行 + 本计划 |

## 实施步骤

- [x] 步骤 1：`verification_evidence.py` + 单元测试（TDD）
- [x] 步骤 2：agent.py 收尾闸门 + conftest env 默认 + 集成测试
- [x] 步骤 3：既有 run_loop/agent 回归 + ruff / py38 扫描 / 架构棘轮（agent.py 基线实测）
- [ ] 步骤 4：文档章节 + README + PR main → cherry-pick win7（§228）→ 双合并 →
      计划删除 PR → worktree/分支清理 → 记忆更新

## 风险评估与依赖

- 闸门默认开但测试环境 conftest 关闭，存量测试零漂移；新用例显式开启。
- 只提醒不硬阻断；每 run 至多一次；所有解析 fail-open（畸形消息忽略）。
- `agent.py` 已超 800 行基线（4854），新增行数按 checker 实测值更新基线；
  `test_agent_run_loop.py` 不改，避免其基线增长。
- win7：py38 注解、独立基线实测值、章节号 §228。
