# 代码任务影响简报（Impact Brief + 仓库种子，P2-Y）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（预研侦察 · 代码任务 Impact Brief）。

## 1. 背景

- `plan_preflight` 的 code 后端（`research_router.classify_research_backend →
  "code"`）侦察仅靠只读 scout agent 自由探索：起点没有仓库基础事实（技术栈 /
  构建测试命令 / 相关候选文件），容易多轮空转或漏掉相邻文件。
- scout 产出只有「相关文件 / 关键事实 / 架构与结构 / 建议起点」四小节，没有面向
  "改动前影响面"的结构化契约（改动层级、state owner、commit sink、不变量、
  未决问题）。
- 对标 ZCode `feature-boundary-planner` 的 Impact Brief 与 claw-code
  TaskPacket（objective / scope / acceptance / verification）：先由
  `project_profiler` 确定性产出仓库基础事实作 scout 种子，再由 scout 输出可解析
  的「影响简报」小节，经既有事实清单通道（detail / client_meta / planner
  context）落地。

## 2. 实现

### 2.1 确定性仓库种子（`backend/orchestration/impact_brief.py`）

- `extract_goal_terms(goal, limit=24)`：从目标文本提取路径 / dotted 标识符 /
  下划线 / CamelCase 词及子词，过滤停用词与过短 token，小写去重保序。
- `scan_candidate_files(root, terms)`：有界遍历（4000 条目 / 内容读 400 文件 /
  8MiB / 单文件 128KiB；`SKIP_DIRS` 与点目录、敏感路径排除）源码文件与测试；
  打分 = 路径命中（文件名全等 6 / 文件名包含 4 / 路径包含 2）+ 内容命中（每术语
  最多 +3）；返回候选相关文件（≤12）与候选相关测试（≤8，按术语命中 + 候选
  文件 stem 匹配）。
- `build_impact_seed(goal, workspace_root)`：`project_profiler.profile_project(
  include_samples=False, include_git=False)`（轻量模式，跳过源码采样与 git
  subprocess，实测全仓 ~0.7s）产出的技术栈 / 框架 / 构建命令 / 测试框架 / lint
  配置 / 目录布局 + 候选文件 / 候选测试；异常 fail-open 返回 None。在 preflight
  中经 `run_in_executor` 异步执行，不阻塞事件循环。
- `render_impact_seed(seed, max_chars=1200)`：压缩为注入 scout 用户消息的种子
  文本（`仓库基础事实（确定性扫描，已核实，可直接作为侦察起点）`）；渲染顺序
  目标关键词 → 候选相关文件 → 候选相关测试 → 构建/测试/lint/技术栈（候选文件
  不被冗长技术栈挤出预算）。
- `summarize_impact_seed(seed)`：`scout_facts_detail["impact_seed"]` 展示元数据
  （`tech_stack` / `build_commands` / `test_frameworks` / `terms` /
  `candidate_files[{path, language, lines, matched_terms}]` /
  `candidate_tests[string]`）。

### 2.2 影响简报输出契约与解析（同模块）

- `IMPACT_BRIEF_SCOUT_SECTION`：追加到 code 后端 scout system prompt —— 在既有
  结构化小节之后再输出 `## 影响简报`，键值 bullet 列出：改动层级 / 目标 / 范围 /
  范围外 / 状态归属 / 提交汇点 / 不变量 / 受影响文件 / 受影响测试 / 验收标准 /
  未决问题（无内容的键省略）。
- `parse_impact_brief(raw)`：保守解析该小节为规范化 `{key: [items]}`（键为
  `change_layer / objective / scope / out_of_scope / state_owners /
  commit_sinks / invariants / affected_files / affected_tests /
  acceptance_criteria / unresolved_questions / notes`）：中英文别名（规范化去
  空白/下划线/星号/反引号、小写）、多行/延续 bullet、未知键与自由行入 `notes`
  （绝不丢信息）；每字段 ≤10 条、每条 ≤240 字符、总条数 ≤48；无小节/空 → None。
- `scout_facts.parse_structured_scout` 把 `## 影响简报` 识别为独立边界小节并
  跳过（不混入 facts/sections，避免与结构化简报重复展示）。

### 2.3 preflight 接线（`backend/orchestration/plan_preflight.py`）

- code 后端分支：解析会话工作区 → `build_impact_seed` → `render_impact_seed`
  文本经 `_scout(..., seed_text=...)` 追加进 scout 用户消息（缓存键仍用原
  goal + 工作区指纹，语义不变）；system prompt 追加 `IMPACT_BRIEF_SCOUT_SECTION`。
- 侦察 detail（`_build_code_scout_detail`）：既有事实清单 + `impact_brief`
  （有则）+ `impact_seed`（有则）；`run_planning_stage` 的 done 事件 detail 与
  `result["scout_facts_detail"]` 同源；`result["impact_brief"]` 进 planner
  context。
- `Planner._build_decomposition_prompt`：识别 `impact_brief` 键且不 JSON dump 进
  「其他上下文」（简报原文已含在 `scout_facts` 文本中）。
- web / academic 后端行为逐字不变；种子构建/解析异常一律降级为无简报。
- plan mode 预检经同一 `run_plan_preflight` 自动获得 tail 文本（原始事实含简报
  小节）与 client_meta（`scout_facts.impact_brief` / `impact_seed`）。

### 2.4 前端展示

- `src/shared/api/types/chatAndEventTypes.ts`：`ImpactBriefMeta` /
  `ImpactSeedMeta`；`ScoutFactsMeta` 增可选 `impact_brief` / `impact_seed`。
- `src/features/send-message/planProgress.ts`：`parseImpactBrief(detail)`（白名单
  键 + 字符串数组，条数/长度兜底）+ `PlanStageState.impactBrief` 单调合并（后续
  缺省事件不抹掉已收到的简报）。
- `src/widgets/chat/FactReconBlock.tsx`：「事实侦察」展开体在事实清单下渲染
  「影响简报」子块（`data-testid="fact-recon-impact-brief"`，中文标签 + 逐条
  列表；实时优先，回落落库 client_meta）。

## 3. 测试

- `backend/tests/unit/test_impact_brief.py`（18 例）：关键词提取（路径/dotted/
  CamelCase/停用词/上限）；候选文件扫描（路径优先排序、敏感路径与跳过目录排除、
  测试匹配、结果上限）；种子构建/缺失根目录/渲染截断/摘要形状；简报解析（中文
  字段、英文别名 + 粗体键、延续行 + notes、下一小节边界、缺失/空返回 None、条数
  与长度上限、prompt 契约含全部键）。
- `backend/tests/unit/test_scout_facts.py` 新增 4 例：影响简报小节（含标题变体）
  不进 facts/sections 且不吞后续未知小节；仅简报输出返回空结构；client_meta 允许
  无 facts 的简报。
- `backend/tests/unit/test_impact_brief_wiring.py`（5 例）：code 后端种子注入 +
  system prompt + 简报落 result/detail/done 事件；web 后端不受影响；无简报小节
  不产出简报但种子仍在；种子构建失败降级；planner 忽略 context 的
  `impact_brief` 键。
- 既有回归：`test_plan_preflight.py` / `test_plan_mode_preflight.py` /
  `test_plan_preflight_m4.py` / `test_plan_preflight_progress.py` 54 passed。
- 前端：`FactReconBlock.test.tsx` 3 例 + `chatStreamStore.planProgress.test.ts`
  1 例；定向 vitest 52 passed；tsc / eslint / prettier 通过。
- ruff / py38 兼容扫描 / 架构棘轮通过（基线 `plan_preflight.py` 882、
  `chatAndEventTypes.ts` 1275；`planner.py` 799 未入基线）。

## 4. 风险与后续

- 种子扫描有界且全 fail-open；`profile_project` 沿用既有安全约束（敏感路径排除、
  采样上限）。
- scout 缓存命中时从缓存 facts 文本解析简报（若缓存内容含该小节）；种子文本不进
  缓存键。
- 简报小节位于 scout 输出尾部，若总输出超过 4000 字符截断可能丢失 → 解析
  fail-open 为无简报（不阻塞规划）。
- 后续可扩展：把简报作为 planner 拆解约束显式渲染（当前原文经 `scout_facts`
  进入 context）；基于简报生成 TaskPacket 级任务字段（writes/验收标准）。
