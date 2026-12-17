# 代码任务 Impact Brief（影响简报 + 仓库种子，P2-Y）

> 2026-12-17 · 第五轮对标（round5）批次 D 之一（预研侦察 · 代码任务 Impact Brief）。
> 对标 ZCode `feature-boundary-planner` 的 Impact Brief（UI Surface Matrix / state
> owner / commit sink / 不变量 / 未决问题）与 claw-code TaskPacket（objective /
> scope / acceptance / verification）语义：Sage 的 code 后端侦察先由
> `project_profiler` 确定性产出仓库基础事实作种子，再由 scout 输出可解析的
> 「影响简报」结构化小节，经既有事实清单通道（detail / client_meta / planner
> context）落地。

## 背景与目标

现状：

- `plan_preflight` 的 code 后端（`research_router.classify_research_backend →
  "code"`）侦察仅靠只读 scout agent 自由探索；scout 起点没有仓库基础事实
  （技术栈 / 构建测试命令 / 相关候选文件），容易多轮空转或漏掉相邻文件。
- scout 产出只有「相关文件 / 关键事实 / 架构与结构 / 建议起点」四小节，
  没有面向"改动前影响面"的结构化契约：改动层级、state owner、commit sink、
  不变量、未决问题等。
- planner 拆解时也没有"爆炸半径"约束；前端事实侦察区块无影响简报视图。

目标（全部 fail-open，不改变 web / academic 后端与既有行为）：

1. **确定性仓库种子**（`backend/orchestration/impact_brief.py`，不调 LLM）：
   - `build_impact_seed(goal, workspace_root)`：`project_profiler.profile_project`
     产出的技术栈 / 构建命令 / 测试框架 / lint 配置 / 目录布局 + 按目标关键词
     打分（路径命中 > 内容命中）的候选相关文件 / 候选相关测试（有界遍历与
     字节预算，敏感路径排除）。
   - `render_impact_seed(seed)`：压缩为 ≤1200 字符的种子文本，注入 code 后端
     只读 scout 的用户消息（`仓库基础事实（确定性扫描，已核实）`）；缓存键
     仍用原 goal（不改变缓存语义）。
   - `summarize_impact_seed(seed)`：供 `scout_facts_detail["impact_seed"]`
     展示元数据。
2. **Impact Brief 输出契约**：code 后端 scout system prompt 追加
   `IMPACT_BRIEF_SCOUT_SECTION` —— 在既有结构化小节之后追加一节
   `## 影响简报`，按键值 bullet 输出：改动层级 / 目标 / 范围 / 范围外 /
   状态归属 / 提交汇点 / 不变量 / 受影响文件 / 受影响测试 / 验收标准 /
   未决问题（无内容的键省略）。
   - `parse_impact_brief(raw)`：保守解析该小节为规范化键的 `{key: [items]}`
     字典（含中英文别名、多行值、未识别行入 `notes`、条数与字符上限）；
     无小节/畸形 → None。
   - `scout_facts.parse_structured_scout` 把 `## 影响简报` 识别为独立边界
     小节（不计入 facts/sections，避免与结构化简报重复展示）。
3. **接线**：
   - `plan_preflight` code 分支：构建种子 → 注入 scout user 消息与 system
     prompt；侦察 detail 增 `impact_brief`（有则）与 `impact_seed`（有则）；
     `result["impact_brief"]` 进 planner context（`Planner` 不再将其 JSON
     dump 进「其他上下文」，原文已含在 `scout_facts` 中）；
   - plan mode 预检经同一 `run_plan_preflight` 自动获得 tail 文本与
     client_meta（无需改 `plan_mode_preflight`）；
   - 前端：`ScoutFactsMeta` 增 `impact_brief` / `impact_seed` 类型；
     `planProgress` reducer 实时解析 detail.impact_brief；`FactReconBlock`
     在事实清单下渲染「影响简报」子块（键名中文标签 + 逐条列表）。
4. **兼容性**：web / academic 后端、既有 scout 输出（无
   `## 影响简报` 小节）逐字不变；任何异常（种子构建 / profiler / 解析）
   降级为无简报，不阻塞 preflight。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/orchestration/impact_brief.py`（新） | `extract_goal_terms` / `scan_candidate_files`（内部）/ `build_impact_seed` / `render_impact_seed` / `summarize_impact_seed` / `IMPACT_BRIEF_SCOUT_SECTION` / `parse_impact_brief` + 上限常量 |
| `backend/orchestration/scout_facts.py` | `parse_structured_scout` 把「影响简报」小节作为独立边界跳过（不入 facts/sections） |
| `backend/orchestration/plan_preflight.py` | code 分支：构建/渲染种子；scout system prompt 追加 `IMPACT_BRIEF_SCOUT_SECTION`；`_scout(..., seed_text="")`；detail builder 增 `impact_brief`/`impact_seed`；`result["impact_brief"]` |
| `backend/orchestration/planner.py` | `_build_decomposition_prompt` 认识 `impact_brief` 键（不 JSON dump 进其他上下文） |
| `src/shared/api/types/chatAndEventTypes.ts` | `ImpactBriefMeta` / `ImpactSeedMeta` 类型；`ScoutFactsMeta` 增可选键 |
| `src/features/send-message/planProgress.ts` | `PlanStageState.impactBrief` + `parseImpactBrief(detail)` 形状校验 |
| `src/widgets/chat/FactReconBlock.tsx` | 「影响简报」渲染子块（实时 + 落库回读），data-testid `fact-recon-impact-brief` |
| `backend/tests/unit/test_impact_brief.py`（新） | 种子 / 渲染 / 解析 / 上限 / fail-open |
| `backend/tests/unit/test_scout_facts.py` | 影响简报小节被跳过 |
| `backend/tests/unit/test_impact_brief_wiring.py`（新） | preflight code 分支（种子注入、prompt、detail、result）、web 不受影响、planner context、detail 事件、缓存兼容 |
| 前端测试 | `FactReconBlock.test.tsx` / `chatStreamStore.planProgress.test.ts`（影响简报渲染与 reducer） |

## 数据与契约

- `impact_seed`（detail 展示元数据，`summarize_impact_seed`）：
  `{tech_stack: string[], build_commands: string[], test_frameworks: string[],
  terms: string[], candidate_files: [{path, language, lines, matched_terms}],
  candidate_tests: string[]}`。
- `impact_brief`（解析产物）：键为 `change_layer / objective / scope /
  out_of_scope / state_owners / commit_sinks / invariants / affected_files /
  affected_tests / acceptance_criteria / unresolved_questions / notes`，
  值为 `string[]`（仅非空键出现）；每字段 ≤10 条、每条 ≤240 字符、总条数 ≤48。
- 上限常量：`IMPACT_SEED_MAX_CHARS=1200`、`MAX_SEED_TERMS=24`、
  `MAX_SEED_CANDIDATE_FILES=12`、`MAX_SEED_CANDIDATE_TESTS=8`、
  `MAX_SEED_CONTENT_FILES=400`、`MAX_SEED_CONTENT_BYTES=8MiB`、
  `MAX_SEED_WALK_ENTRIES=4000`。
- 解析别名（规范化：去空白/下划线/星号/反引号，小写）：中英文均可，如
  「改动层级 / 变更层级 / change layer」「状态归属 / 状态 owner /
  state owner(s)」「提交汇点 / commit sink(s)」「不变量 / invariants」
  「受影响文件 / affected files」「未决问题 / unresolved questions」。

## 实施步骤

- [ ] 步骤 1：`impact_brief.py` 种子构建 + 渲染 + 解析 + 单测（`test_impact_brief.py`）。
- [ ] 步骤 2：`scout_facts.py` 跳过影响简报小节 + 单测。
- [ ] 步骤 3：`plan_preflight.py` code 分支接线 + `planner.py` 键处理 + 接线单测。
- [ ] 步骤 4：前端类型 / planProgress / FactReconBlock + vitest。
- [ ] 步骤 5：全量门禁（ruff / py38 / tsc / eslint / prettier / vitest 定向 /
  pytest 定向 / architecture ratchet 基线更新）+ 技术文档章节 + subagent code review。
- [ ] 步骤 6：双分支 PR（main + release/win7，章节号按合并时点对齐）→ CI 绿
  → squash merge → 计划删除 docs PR 双分支 → 清理 worktree/分支 → 更新记忆。

## 风险评估与依赖

- **确定性/性能**：种子扫描有界（遍历 4000 条 / 内容读 400 文件、8MiB 上限 /
  单文件 128KiB），敏感路径排除，`profile_project` 复用既有逻辑；异常全
  fail-open。
- **缓存语义**：scout 缓存键保持原 goal + 工作区指纹；种子文本只进 user
  消息不进缓存键；缓存命中时从缓存 facts 文本解析简报（若其含该小节）。
- **架构棘轮**：`plan_preflight.py` 在基线（824）；`chatAndEventTypes.ts`
  在基线（1235）；`planner.py` 795 行（未入基线，+2 行 ≤800）。按实值更新
  基线。
- **前端兼容**：`impact_brief`/`impact_seed` 为可选字段；旧会话落库
  client_meta 无该键时区块不渲染。
- **依赖**：无新表/无迁移；复用 `project_profiler`、`scout_facts`、
  `plan_progress` detail 通道。
