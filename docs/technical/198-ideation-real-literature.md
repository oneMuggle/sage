# 选题真实文献：种子文献对照真实文献池核验（P2-1）

> 2026-12-06 新增。补齐选题构思的最后一块短板：`seed_literature` 此前完全由 LLM
> 生成（标题可能虚构、作者/年份/URL 缺失）。现在 finalize 会把种子条目对照
> workspace 内**已收集的真实文献池**做确定性标题匹配，命中者以真实元数据替换
> 并标注 `is_verified`。
> 计划：`docs/plans/2026-12-06_ideation-real-literature.md`（已完成）。

## 一、模型（`backend/research_ideation/models.py`）

- `SeedLiterature` 新增（带默认值，向后兼容）：
  `is_verified: bool = False`、`verified_paper_key`、`verified_url`。
- 真实元数据替换时保留原有的 `relevance_note`。

## 二、核验逻辑（`backend/research_ideation/literature_verify.py`）

- `collect_workspace_papers(workspace_path)`：只读扫描
  - `<workspace>/.sage/literature_runs/*/papers.jsonl`（run 直产）
  - `<workspace>/.sage/**/passport/papers.jsonl`（护照导出）
  按 `paper_key`（缺省时用归一标题）去重；坏行/目录缺失容错跳过（warning）。
- `match_paper(title, papers)`：归一标题（小写、去标点、空白折叠）后
  - 完全相等 → 1.0；
  - 一方包含另一方（英文 ≥8 字符；CJK ≥4 字）→ 1.0；
  - 否则 token 集合 Jaccard；取最高分且 ≥ 0.6（`MATCH_THRESHOLD`）。
- `verify_seeds(seeds, papers)`：命中 → 以真实 `title/authors/year/url` 替换
  （`year` 支持 "2024" 字符串与夹杂文本提取）+ `is_verified=True` +
  `verified_paper_key`/`verified_url`；未命中保留原样标未核验。

## 三、Agent 接线（`agent.py finalize`）

- brief 生成后，若 `session.workspace_id` 存在 → 收集文献池并核验；
- 无 workspace 或文献池为空 → 全部未核验（与旧行为一致，接口不变）。

## 四、REST / 前端

- `SeedLiteratureDTO` 增加 `is_verified/verified_paper_key/verified_url`。
- IdeationStage 种子列表：已核验（primary 徽标）/未核验（muted 徽标）；
  已核验且有 URL → 「原文」新窗口链接。

## 五、测试

- `test_literature_verify.py`（11 例）：收集（双来源/去重/坏文件容错/缺失目录）、
  匹配（精确/大小写标点/包含/CJK/无命中）、核验（真实元数据替换/空池/URL）。
- `test_agent.py` 追加 2 例：workspace 文献池 → finalize 命中种子核验；
  无 workspace → 全部未核验。
- 前端 `IdeationStage.test.tsx`（2 例）：徽标 + 真实链接；产物登记数量。
- 回归：research_ideation 全套 60 passed、research_pipeline 全套、IPC contract。

## 六、相关文档

- [§190 科研流水线状态机与 checkpoint 推进闭环](./190-research-pipeline-state-machine.md)
- [§191 文献调研 HTTP API 与科研工作区接管](./191-literature-http-api.md)
- [§192 科研流水线阶段产物链与护照贯穿](./192-research-pipeline-artifact-chain.md)

## 七、对标优化 P0：选题新颖性核验（Scoop Check）

> 2026-12-20（对标 ResearchStudio scoop_check / 双通道碰撞检索，M1 批次）

- 新模块 `backend/research_ideation/novelty_check.py`：
  - LLM 四轴拆解（problem_framing / core_mechanism / key_insight / application_domain）
    + `signature_terms`（3–5）+ `alias_terms`（2–4）；LLM 不可用/解析失败回退
    `key_concepts` 确定性词项；
  - 双通道时间窗：signature 近 10 个月 / alias 近 48 个月（无日期保留，更早丢弃）；
    通道内 overlap 打分 0–4（标题精确命中=4，否则按命中词项数封顶，0 分丢弃）→
    `level = 5 − max_overlap`（5 no_overlap … 1 full_overlap）；
  - 确定性 delta：最接近先验 + 建议分歧轴；候选标题去重按 overlap 取高排序（报告上限 10）；
  - 默认检索 `openalex_search`（urllib，fail-soft）；无 LLM / 无检索 / 无候选 →
    `status="unverified"` 显式降级（不阻塞），原因写入 `reasons`。
- 路由：`POST /api/v1/research-ideation/novelty-check` `{session_id}`（需已 finalize
  的 RQ Brief，否则 409）；`create_ideation_router` 增可选 `search_fn`（测试注入）。
- 评测：benchmark 新类 `novelty_check`（5 例：overlap / level / 词项解析 / 双通道窗）。

## 八、对标优化 P1：选题契约（IdeaSpark 式）+ pattern 参考库（2026-12-21）

> 对标 ResearchStudio IdeaSpark bottleneck / method_lineage / user_direction（M2 批次，全部 advisory）

- `RQBrief` 新增字段（全默认值，旧会话兼容）：`bottleneck_statement`（领域失败机制，
  只写问题不写解法）、`method_lineage`（`MethodLineageNode{name, age_years, provenance}`）、
  `user_direction` / `excluded_direction`（会话原文逐字摘录）、
  `user_direction_disposition`（`{verdict: adopted|departed|n_a, reason}`）。
- 质量门禁新增三块（并入 `QualityReport`，advisory 不阻塞）：
  - `check_bottleneck`：缺 → `missing_bottleneck`；`[cite:key]` <2 →
    `bottleneck_needs_citations`；含「我们提出/we propose」类解法措辞 →
    `bottleneck_mentions_solution`；
  - `check_user_direction`：方向 span 必须逐字命中原文（`direction_not_grounded`）+
    有方向须给处置（`missing_direction_disposition` / `invalid_direction_disposition`）+
    departed 需理由（`departed_without_reason`）；
  - `check_method_lineage`：祖先节点 `age_years > 16` → `old_method_lineage`（旧法重提提示）。
- finalize prompt/解析与 DTO 透传（`MethodLineageNodeDTO`/`UserDirectionDispositionDTO`）；
  前端 `research-ideation/types.ts` 补可选字段。
- lean pattern 库：`backend/skills/skill_md/shipped/research-ideation/references/ideation-patterns.md`
  （15 pattern Definition/Operational signature/When to apply + anti-patterns 仅审计用），
  SKILL.md「按需参考」指向它。
- 评测：benchmark 新类 `ideation_contract`（4 例）。

## 九、构思轮次参数化 + 达顶软着陆（2026-12-27）

- 轮次上限从写死 10 常量变为参数：`models.DEFAULT_MAX_TURNS=10` / `MIN_MAX_TURNS=4` /
  `MAX_MAX_TURNS=40`（`IdeationSession.max_turns` 默认引用 `DEFAULT_MAX_TURNS`）；
  `POST /start` 增可选 `max_turns`（4–40，越界 422）；落库 `ideation_sessions.max_turns` 列（已存在，无迁移）。
- 达顶不再只能 409 硬停：新增 `POST /extend` `{session_id, additional_turns: 1–40}`——
  会话不存在 404 / 已 finalize 或超 40 上限 409 / session_id 非法 400 / additional_turns 越界 422；
  `store.update` 同步写回 `max_turns`。`turn()` 达上限报错文案改为提示「extend the session or call finalize()」。
- 前端：IdleView 三档轮数选择（快速 4 / 标准 10 / 深入 20，默认标准）；对话到顶
  （`turns.length >= maxTurns`）禁用输入框并展示「已达轮次上限（N 轮）」+「再聊 5 轮」（`/extend`，
  扩展量 `min(5, ceiling - maxTurns)`）+「生成 RQ Brief」；达全局上限（`maxTurns >= max_turns_ceiling`）
  时隐藏扩展按钮、提示生成 Brief（`SessionResponse.max_turns_ceiling = MAX_MAX_TURNS` 下发）；
  标题栏轮数钳制显示 `min(turns.length, maxTurns)/maxTurns`（`max_turns` 按 turn 计，含首条
  agent 发言，一次 `turn()` 追加 user+agent 两条，可能比上限多 1 条——口径沿用旧语义）；
  `ideationStore.start(direction, workspaceId?, maxTurns?)` / `extend(additionalTurns)`（isLoading
  重入保护）；IPC `research_ideation_extend`（manifest 562）。
- 测试：agent 4 例（start 透传 / extend 持久化 / 终态拒绝 / 上限拒绝）+ router 5 例
  （start 透传与 422 / extend 200·409·400+422）+ store 1 例（update 写回 max_turns）
  + 前端 IdeationStage 3 例 + ideationStore 3 例。

## 十、构思收敛判据（4 信号）+ 收敛提示条（2026-12-27）

- `intent_detector`：prompt 增 4 项收敛判据信号（`rq_clear` / `falsification_ready` /
  `direction_settled` / `scope_bounded`，对标 ARS Socratic convergence criteria）；
  LLM 返回 `signals` 时 ≥3 项为真即判收敛（容忍 "true" 字符串）；未返回 signals 时回退旧
  `intent` 字符串语义；棘轮不变（仅 EXPLORING→CONVERGING）。
- 前端 `IdeationStage`：`status==='converging'` 在对话区顶部显示提示条「对话已进入收敛
  （判据达标），建议现在生成 RQ Brief。」
- 测试：`test_intent_detector.py` +4 例；`IdeationStage.test.tsx` +2 例。
