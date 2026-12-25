# 编辑感知验证证据账本（P2-V）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（任务规划 · 验证证据）。

## 1. 背景

- 主 agent 修改代码文件后直接收尾时，没有「最后一次代码编辑之后是否有新鲜
  测试/校验证据」的检查（hermes `verification_evidence` / verify-on-stop）；
- 现有 `tdd_guard` 只覆盖编排 lane 的 TDD 顺序，主对话 `run_loop` 无类似
  账本；prose/文档修改不应触发验证提醒；
- 复用既有命令白名单：`tdd_guard` 测试命令识别（pytest / vitest / jest /
  npm test / cargo test …）+ acceptance 探测表（pytest / tsc）+ 类型检查
  （mypy / ruff / pyright / eslint）。

## 2. 实现

### 2.1 账本模块（`backend/chat/verification_evidence.py`）

- `is_code_path(path)`：代码扩展名白名单（`.py/.ts/.tsx/.js/.go/.rs/.sh/...`，
  含 json/yaml/toml 配置）；`.md/.txt/.rst/.tex/.docx/.pptx/.csv/...` 等
  prose/文档文件返回 False（verify-on-stop 只针对代码）；
- `is_verification_command(command)`：先复用 `TddGuard.is_test_command`
  （支持 `&&`/`||`/`;`/`|` 复合段），再补 acceptance 名（tsc/mypy/ruff/
  pyright/eslint）、`npx <binary>` 与 npm/yarn/pnpm `test|typecheck|lint`
  脚本（不含 build）；前导 `FOO=1` 环境赋值跳过；
- `VerificationEvidenceLedger`：按序事件流记录代码编辑（`code_edit`）与
  通过的验证运行（`verify_pass`）；`needs_verification()` = 有代码编辑且
  最后一次代码编辑之后无 `exit_code == 0` 的验证运行（失败/未知退出码不算
  新鲜证据；prose 编辑不使代码证据失效）；
- `analyze_messages(messages)`：从 run 消息序列重建账本（assistant
  `tool_calls` 中 `WRITE_TOOLS` 编辑路径 + shell 工具 command/按
  `tool_call_id` 配对的 tool 结果 `exit_code`；apply_patch 的 patches 路径；
  截断输出用正则兜底；全 fail-open）；
- `build_verify_gate_reminder(ledger)`：受 `SAGE_VERIFY_ON_STOP` 门控
  （默认开，`0/false/off/no` 关闭）；需要验证时返回含最后编辑路径的提醒
  文本，否则 None。

### 2.2 run_loop 收尾闸门（`backend/core/legacy/agent.py`）

`if not response.tool_calls:` 路径内、todo 完成闸门之后：未提醒过本 run 时
解析当前 `messages` 重建账本，命中则注入一次 system 提醒并 `continue`
（每 run 至多一次 `_verify_gate_nudged`，不硬阻断，异常 fail-open）。
测试环境 conftest 默认 `SAGE_VERIFY_ON_STOP=0`（存量测试零漂移），新用例
显式开启。

## 3. 测试

- `backend/tests/unit/test_verification_evidence.py`（59 例 parametrize）：
  代码/prose 路径分类、验证命令白名单（含正反例）、账本新鲜度/失败验证/
  未知退出码/prose 不失效、消息解析（编辑后无验证、通过/失败验证、
  编辑后证据再变旧、prose-only、apply_patch、畸形消息容错）、env 门控默认开；
- `backend/tests/unit/test_agent_run_loop_verify_gate.py`（8 例）：代码编辑
  收尾触发一次提醒、prose 不触发、新鲜通过测试不触发、失败测试触发、
  非验证命令不算证据、env 关闭、每 run 至多一次、验证后再编辑再次触发；
- 既有 `test_agent_run_loop.py` 58 passed；ruff / py38 扫描 / 架构棘轮通过。

## 4. 风险与后续

- 闸门只提醒不阻断；每 run 至多一次；消息解析全 fail-open。
- 编辑识别基于 `WRITE_TOOLS` 工具名；经 shell 重定向改文件不纳入账本。
- `agent.py` 基线在本次按实测值更新（4854 → 4884）。
