# 上下文管理 P1-12：read_file 重复读取去重（2026-12-06）

## 背景与目标

Agent 循环里模型经常重复读取同一文件（同 path/offset/limit）。每次重复都把
同样的内容再次注入上下文，占用窗口并抬高压缩频率。对标 ZCode 的
"Wasted call — file unchanged" 与 hermes 的"压缩代 read-dedup"：

1. 同一 run 内对**同 path/offset/limit 且文件未变**（mtime_ns + size + ino）
   的重复读取，返回短 stub 而非全文。
2. 任意上下文压缩（机械层或最终准入）后、以及每个 run 开始时，重置去重状态——
   摘要可能已丢掉原文，再用 stub 会让模型误以为内容仍在上下文。
3. `SAGE_READ_DEDUP=0` 可关闭（默认开）；仅对未截断的普通文件生效，
   压缩包条目与 `via_reference` 路径不参与。

## 涉及文件

- `backend/tools/file_tool.py` — `ReadFileTool` 增加去重登记/重置与 stub 返回
- `backend/core/legacy/agent.py` — run 起点与压缩后调用 `_reset_read_dedup()`
- `backend/tests/unit/test_read_dedup.py` — 新增单测
- `backend/tests/unit/test_agent_run_loop.py` — 压缩后重置的接线用例
- `docs/technical/185-context-management-optimization.md` — §8.3
- `architecture-baseline.json` — 按实际行数更新

## 技术方案

`ReadFileTool` 实例内维护 `{(resolved_path, offset, limit): (mtime_ns, size, ino,
total_lines, version)}`（dict 插入序淘汰，上限 200 条）：

- 命中且 stat 完全一致 → 返回 `success=True`，content 为
  `{total_lines, content: "[重复读取已跳过] …", path, truncated: False,
  original_bytes, version, deduped: True}`；
- 未命中 → 正常读取，成功后登记当前 stat/total_lines/version；
- 文件被写/编辑 → mtime/size 变化 → 自然失效（无需写工具联动）；
- `reset_read_dedup()` 清空表格；agent 在 `run_loop` 起点与
  `_compact_if_over_budget` 实际压缩（`report.layers_applied` 非空）后调用。

## 实施步骤

- [x] 步骤 1：创建 worktree `feat/context-mgmt-p1-12-read-dedup`
- [x] 步骤 2：file_tool 去重实现（环境开关 / 插入序淘汰 / stat 校验）
- [x] 步骤 3：agent 重置接线（run 起点 + 压缩后 + 急救/溢出恢复后）
- [x] 步骤 4：新增单测（命中/失效/重置/开关/截断/淘汰/压缩接线；115 passed）
- [x] 步骤 5：docs §8.3 + 基线（agent.py 4652 / test_agent_run_loop.py 1495 / file_tool.py 853）
- [x] 步骤 6：定向测试 + ruff + py38 + 架构检查
- [ ] 步骤 7：review → commit → push → PR → CI
- [ ] 步骤 8：合并后 cherry-pick 到 release/win7

## 风险

| 风险 | 缓解 |
|---|---|
| 压缩后 stub 误导（原文已被摘要丢弃） | 任意压缩生效后与每个 run 起点都重置 |
| 文件在同 stat 下被改写（罕见） | 同时比对 mtime_ns/size/ino；写入工具本身走原子替换 |
| 模型需要强制重读 | 改变 offset/limit 即视为新读取；文档说明 |
