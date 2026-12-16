# 记忆去重合并 Phase 5：长期记忆视图与记忆页默认口径

> 在 `fix/memory-dedupe-opt`（main）与 `fix/memory-dedupe-opt-win7` 实施。

## 背景

`/memory/list` 的 `type=all`/缺省值合并 working + session_summary + episodic +
semantic；前端记忆页一直以 `all` 为默认，导致原始工作消息和会话摘要也被计入
“记忆总数”，即使长期记忆合并正常，页面数量仍随对话增长，用户会误以为去重失效。

## 技术方案

### 后端

- `GET /memory/list` 新增 `type=long_term`：只合并 episodic + semantic，
  `source_breakdown.working/session_summary` 固定为 0；`total` 与分页、
  agent_id 过滤口径与原分层一致。
- 不改 `type=all`/缺省值行为，保持既有 API 契约与测试。

### 前端

- `MemoryFilter` 增加 `long_term`，文案“长期记忆”。
- `MemoryBrowser` 默认 `initialType='long_term'`；`Memory` 页显式传
  `initialType="long_term"`。
- `memoryApi.getMemories` 类型联合增加 `long_term`；Electron 透传无需改。

### 测试

- 后端 `test_routes_memory_three_tier.py`：`type=long_term` 排除 working /
  session_summary，只含 episodic + semantic，breakdown 与 total 一致。
- 前端 `MemoryBrowser.test.tsx`：默认请求 `long_term`；agent 筛选后的
  getMemories 末次调用类型改为 `long_term`。
- 导出仍用 `getMemories(undefined)` 导出全量（原契约保持不变）。

## 涉及文件

- `backend/api/legacy_memory_list_routes.py`
- `backend/tests/integration/test_routes_memory_three_tier.py`
- `src/widgets/memory/memoryBrowserParts.tsx`
- `src/widgets/memory/MemoryBrowser.tsx`
- `src/pages/Memory.tsx`
- `src/shared/api/memoryApi.ts`
- `src/widgets/memory/__tests__/MemoryBrowser.test.tsx`
- `docs/technical/04-memory.md`

## 步骤

- [x] 1. 后端 long_term 分支 + 测试
- [x] 2. 前端筛选/默认值 + 测试
- [x] 3. 文档 + 两分支验证/提交/push
