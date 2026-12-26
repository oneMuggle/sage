# sage 学术科研功能优化方案

> **创建日期**: 2026-11-30
<<<<<<< HEAD
> **状态**: 规划草案（底座已交付，见 §0）
=======
> **状态**: M1 已交付（main #3408/#3414/#3417；win7 #3420/#3419，2026-12-01）
>>>>>>> origin/main
> **参考项目**: `/home/fz/project/ResearchStudio`（Microsoft，IdeaSpark + Paper2Reel）
> **参考项目**: `/home/fz/project/academic-research-skills`（ARS v3.24.5，全流程 10 阶段）
> **前置文档**: `docs/plans/2026-11-29_literature-pipeline-enhancement.md`（已规划 P0–P4）

---

## 0. 已交付底座（2026-11-30）

PR #3394 / #3399 交付 `backend/research_project/` 模块，作为本计划 M1–M6 的底座：

| 能力 | 位置 |
|---|---|
| 领域模型（ResearchProject / PhaseRecord / TopicCard / Feasibility / ResearchGap） | `backend/research_project/models.py` |
| 阶段状态机（顺序推进 + 非法转换校验） | `backend/research_project/state_machine.py` |
| SQLite 仓储（事务守卫 + 并发安全读改写） | `backend/research_project/store.py` |
| 选题服务（Gap 识别 + 选题卡片生成） | `backend/research_project/topic_selection.py` |
| 可行性报告渲染（Markdown） | `backend/research_project/feasibility_report.py` |
| 6 种研究模式库 | `backend/research_project/patterns.py` + `patterns.yaml` |
| REST API（CRUD + advance-phase） | `backend/research_project/router.py` |

本计划 M1 的 `RQBrief` / `ResearchIdeationAgent` 在此底座上扩展，**不重复实现**选题卡片与
可行性报告。后续 M2–M6 复用 `backend/research_project/` 的阶段状态机与产物存储。

---

## 1. 现状与差距分析

### 1.1 sage 现有学术能力（已实现）

| 能力 | 状态 | 实现位置 |
|---|---|---|
| 文献站点 Profile 体系 | ✅ | `backend/literature/sites/` |
| 五契约内核流水线 | ✅ | `backend/literature/pipeline/` |
| Claims 三层核验（L1+L2a+L2b）| ✅ | `backend/literature/verify.py` |
| Evidence Ledger 溯源账本 | ✅ | `backend/literature/ledger.py` |
| 语义 Claim Support（L3b）| ✅ | `backend/literature/knowledge.py` |
| Rubric 四维评审 | ✅ | `backend/literature/rubric.py` |
| 元数据验证（Crossref/OpenAlex/S2）| ✅ | `verify-metadata` CLI |
| 受控浏览器检索 | ✅ | `backend/skills/builtin/academic_adapters.py` |
| PPT 生成（ppt-master 集成）| ✅ | `backend/services/ppt_master_adapter.py` |

### 1.2 三个参考项目对比

| 维度 | ResearchStudio | ARS v3.24.5 | sage 现状 |
|---|---|---|---|
| **选题构思** | IdeaSpark（方向→想法卡） | deep-research（Socratic 探索） | ❌ 无 |
| **文献调研** | 依托 IdeaSpark 内嵌 | 13-agent + S2 验证 + PRISMA | ✅ 五契约内核 + 站点体系 |
| **引用验证** | Semantic Scholar API | 三角验证（S2+Crossref+OpenAlex）| ✅ 已有（L2b）|
| **完整性门禁** | 无 | 7-mode failure checklist | ❌ 无（已规划 P1）|
| **论文写作** | 无 | 12-agent 结构化写作 | ❌ 无 |
| **同行评审模拟** | 无 | 7-agent 多视角评审 | ⚠️ Rubric（非多 Agent）|
| **系统综述筛选** | 无 | SR-Screener（PRISMA）| ❌ 无 |
| **产出物扩展** | Poster/Video/Blog/Reel | LaTeX/PDF/DOCX | ⚠️ ppt-master 已有 |
| **统一产物契约** | 无（skill 文件） | Material Passport | ❌ 分散（已规划 P2）|
| **跨模型验证** | 无 | 可选 dual-model DA | ❌ 无 |
| **协作深度观察** | 无 | Collaboration Depth Observer | ❌ 无 |

### 1.3 sage 的独特优势（参考项目不具备）

1. **桌面应用 + Electron**：本地运行，可集成 OS 级功能
2. **受控浏览器**：CNKI、xueshu789 等中文站点直接检索，无需 API
3. **离线优先**：内网气隔模式可工作，适合机构内网用户
4. **ppt-master 集成**：可原生生成 PPTX，而 ARS 仅生成文本/PDF
5. **记忆系统**：可积累研究偏好、历史课题上下文
6. **编排引擎**：已有 Skill 调度基础设施，可复用

---

## 2. 优化方案（分层递进）

### M1：研究构思与选题（IdeaSpark 启发）

**目标**：从模糊研究方向到结构化研究问题（RQ Brief）。

**为什么 sage 适合做这件事**：sage 有受控浏览器和记忆系统，可以在用户探索阶段主动检索相关文献，并结合用户历史研究偏好给出个性化建议，这是纯 skill 项目做不到的。

**功能设计**：

```
用户输入（模糊方向）
        │
        ▼
┌─────────────────────────────────┐
│  ResearchIdeation Agent          │
│  - 意图识别：探索型 vs 目标型     │
│  - 苏格拉底式对话（最多 10 轮）   │
│  - 每 3 轮自动检索相关文献       │
│  - 结合用户记忆（研究偏好）       │
└─────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────┐
│  RQ Brief                        │
│  - 研究问题（明确、可检验）       │
│  - 初步假设                      │
│  - 关键概念定义                  │
│  - 潜在方法路径                  │
│  - 相关文献种子集（5-10 篇）     │
└─────────────────────────────────┘
```

**关键差异化**（vs ARS/ResearchStudio）：

- **内网兼容**：选题阶段文献检索走 CNKI/xueshu789 适配器，不依赖 S2
- **记忆驱动**：结合用户历史课题，避免重复调研，识别研究脉络
- **浏览器辅助**：可实时展示检索结果页面，用户直观判断相关性

**实施步骤**：

<<<<<<< HEAD
- [ ] **M1.1** 定义 `RQBrief` Schema
  - 文件：`backend/research/ideation/models.py`
  - 字段：`research_question`, `hypotheses[]`, `key_concepts[]`, `method_hints[]`, `seed_literature[]`, `user_intent`（exploratory|goal_oriented）

- [ ] **M1.2** 实现 `ResearchIdeationAgent`
  - 文件：`backend/research/ideation/agent.py`
  - 核心：苏格拉底对话 + 意图检测（每 3 轮判断用户是想继续探索还是收敛）
  - 复用：`backend/literature/search.py` 做文献种子检索

- [ ] **M1.3** 意图检测逻辑（参考 ARS Socratic Mentor）
  - 探索型：禁用自动收敛，提高最大轮数，不主动建议写总结
  - 目标型：标准收敛行为，主动推进到 RQ Brief 生成

- [ ] **M1.4** 前端对话框（嵌入现有聊天界面）
  - 组件：`ResearchIdeationPanel.tsx`
  - 状态：`exploring` / `converging` / `brief_ready`

- [ ] **M1.5** API 路由
  - `POST /api/v1/research/ideation/start` — 开始对话
  - `POST /api/v1/research/ideation/turn` — 用户输入一轮
  - `POST /api/v1/research/ideation/finalize` — 生成 RQ Brief
=======
- [x] **M1.1** 定义 `RQBrief` Schema
  - 文件：`backend/research_ideation/models.py`
  - 字段：`research_question`, `hypotheses[]`, `key_concepts[]`, `method_hints[]`, `seed_literature[]`, `user_intent`（exploratory|goal_oriented）

- [x] **M1.2** 实现 `ResearchIdeationAgent`
  - 文件：`backend/research_ideation/agent.py`
  - 核心：苏格拉底对话 + 意图检测（每 3 轮判断用户是想继续探索还是收敛）
  - M1 范围：`seed_literature` 为 LLM 建议（非真实检索），真实检索留给 M2

- [x] **M1.3** 意图检测逻辑（参考 ARS Socratic Mentor）
  - 探索型：禁用自动收敛，提高最大轮数，不主动建议写总结
  - 目标型：标准收敛行为，主动推进到 RQ Brief 生成

- [x] **M1.4** 前端对话框（嵌入现有聊天界面）
  - 组件：`src/features/research-ideation/IdeationPanel.tsx` + `ideationStore.ts`
  - 状态：`exploring` / `converging` / `brief_ready`

- [x] **M1.5** API 路由
  - `POST /api/v1/research-ideation/start` — 开始对话
  - `POST /api/v1/research-ideation/turn` — 用户输入一轮
  - `POST /api/v1/research-ideation/finalize` — 生成 RQ Brief

- [x] **Skill Trigger**
  - 文件：`backend/skills/skill_md/shipped/research-ideation/SKILL.md`

**交付 PR**：main #3408（后端）/#3414（前端）/#3417（Skill）；release/win7 #3420（后端+Skill，cherry-pick + py38 兼容回退）/#3419（前端同步）
>>>>>>> origin/main

**验证标准**：
- 探索型对话不会在用户仍在探索时强行收敛
- RQ Brief 包含至少 5 篇来自实际检索的种子文献
- 内网环境下可完整运行

---

### M2：论文结构化写作辅助

**目标**：从 RQ Brief 到论文初稿（结构化草稿，不是完整自动写作）。

**设计原则**：sage 不做"一键写完整论文"（ARS 已有，效果有限且争议大），而是做"结构化学术写作脚手架"——帮助用户组织思路、逐节生成、持续验证。

**功能设计**：

```
RQ Brief + 文献调研 Passport
        │
        ▼
┌─────────────────────────────────┐
│  Outline Architect               │
│  - 根据研究类型选模板            │
│    (IMRaD / 文献综述 / 理论分析) │
│  - 生成大纲（用户确认后才继续）  │
└─────────────────────────────────┘
        │ 用户确认
        ▼
┌─────────────────────────────────┐
│  Section Writer（逐节）          │
│  - 每节独立生成，引用绑定文献池  │
│  - 每节自动做 claim 核验         │
│  - 用户可修改后继续下一节        │
└─────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────┐
│  Draft Assembly                  │
│  - 合并各节 + 生成参考文献列表   │
│  - 做整体完整性检查（复用 P1）   │
│  - 输出 MD + 可选 DOCX/PDF       │
└─────────────────────────────────┘
```

**关键差异化**：

- **逐节确认**：用户控制每一节，不是黑盒一次性生成（ARS 的 v3.0 反思揭示了全自动的问题）
- **引用即时验证**：每节写完就调 P0 引用验证，不是最后才发现幻觉引用
- **与现有流水线衔接**：RQ Brief 来自 M1，文献池来自现有 literature pipeline

**实施步骤**：

- [ ] **M2.1** 论文模板系统
  - 文件：`backend/research/writing/templates/`
  - 模板：`imrad.yaml`, `literature_review.yaml`, `theoretical.yaml`, `case_study.yaml`
  - 每个模板定义：节结构、各节指引、典型字数范围

- [ ] **M2.2** `OutlineArchitect`
  - 文件：`backend/research/writing/outline.py`
  - 输入：RQ Brief + 文献调研 passport
  - 输出：带各节摘要提示的大纲（用户确认）

- [ ] **M2.3** `SectionWriter`（逐节写作）
  - 文件：`backend/research/writing/section_writer.py`
  - 核心：每节生成时只传入该节相关文献 + 大纲上下文，避免幻觉
  - 集成：每节完成后调 `CitationVerifier`（P0）+ `ClaimVerifier`（现有 L2a）

- [ ] **M2.4** `DraftAssembler`
  - 文件：`backend/research/writing/assembly.py`
  - 合并各节，生成参考文献列表（复用 `build_references`），调用 P1 完整性门禁

- [ ] **M2.5** 前端写作界面
  - 组件：`PaperDraftEditor.tsx`（分节展示，每节独立编辑/确认）
  - 状态：每节 `drafting` / `reviewed` / `final`

**验证标准**：
- 生成的每节引用都能通过 P0 验证器
- 大纲确认前不开始写作
- 内网环境可完整运行

---

### M3：同行评审模拟（Academic Paper Reviewer 启发）

**目标**：在提交前获得多视角结构化反馈，提前发现论文弱点。

**设计原则**：不做"接受/拒绝"决策（ARS 明确指出这不合适），只做"改进建议清单"。

**功能设计**（简化版，3 个视角而非 ARS 的 7 个）：

| 视角 | 关注点 | 来源 |
|---|---|---|
| **方法学审稿人** | 研究方法适当性、有效性威胁 | 参考 ARS methodology_reviewer |
| **领域审稿人** | 文献覆盖度、研究空白对接 | 参考 ARS domain_reviewer |
| **魔鬼代言人** | 核心假设挑战、对立观点 | 参考 ARS Devil's Advocate（含 Concession Threshold） |

**关键差异化**：

- **魔鬼代言人 Concession Threshold**（参考 ARS v3.0）：每次反驳前打分 1-5，<4 分时维持原攻击，避免谄媚式快速让步
- **基于 sage 的 rubric 扩展**：复用现有四维 rubric 作为方法学审稿的基础，扩展文献覆盖度维度
- **输出是改进清单**，不是 Accept/Reject 决定

**实施步骤**：

- [ ] **M3.1** 定义 `ReviewReport` Schema
  - 文件：`backend/research/review/models.py`
  - 字段：`perspective`, `strengths[]`, `concerns[]`, `suggestions[]`, `claims_challenged[]`

- [ ] **M3.2** 实现三个审稿 Agent
  - 文件：`backend/research/review/reviewers.py`
  - 方法学：扩展现有 `rubric.py` 的方法维度
  - 领域：对比文献池，检查覆盖度和遗漏
  - 魔鬼代言人：实现 Concession Threshold Protocol

- [ ] **M3.3** `ReviewCoordinator`
  - 文件：`backend/research/review/coordinator.py`
  - 并行运行三个视角，合并去重，输出结构化改进清单

- [ ] **M3.4** 前端展示
  - 组件：`PaperReviewPanel.tsx`（三栏，每栏一个视角）

**验证标准**：
- 魔鬼代言人不连续让步（concession rate < 30%）
- 三个视角的 concerns 不重复（去重有效）
- 每个 suggestion 有对应的论文位置

---

### M4：系统综述筛选（SR-Screener 启发）

**目标**：支持 PRISMA 标准的系统综述文献筛选流程。

**适用场景**：用户做系统性文献综述（Systematic Literature Review），需要从大量检索结果中按协议筛选纳入/排除。

**功能设计**：

```
检索结果（RIS/JSON/CSV 导入）+ 筛选协议
        │
        ▼
┌─────────────────────────────────┐
│  StudyScreener                   │
│  - 双人盲筛（AI Reviewer A + B） │
│  - 冲突由第三 AI 仲裁           │
│  - 人工可随时介入覆盖            │
└─────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────┐
│  PRISMA 流程图 + 筛选日志        │
│  - 识别/筛选/合格/纳入 四阶段数 │
│  - 排除原因分类统计              │
│  - 导出 RIS 分组（纳入/排除）   │
└─────────────────────────────────┘
```

**关键差异化**：

- **与现有文献流水线集成**：搜索结果可直接流入筛选，不需要额外导入导出
- **支持 CNKI 中文文献**：现有适配器已支持 CNKI，筛选协议同样适用
- **轻量版**：不做 ARS 的完整 4-agent 架构，简化为"双筛+仲裁"

**实施步骤**：

- [ ] **M4.1** 定义 `ScreeningProtocol` Schema
  - 文件：`backend/research/screening/models.py`
  - 字段：`inclusion_criteria[]`, `exclusion_criteria[]`, `study_types[]`, `date_range`

- [ ] **M4.2** `StudyScreener`（双筛 + 仲裁）
  - 文件：`backend/research/screening/screener.py`
  - 两次独立筛选 + 冲突检测 + 仲裁

- [ ] **M4.3** PRISMA 流程统计
  - 文件：`backend/research/screening/prisma.py`
  - 输出四阶段数字 + 排除原因分布

- [ ] **M4.4** 导入/导出
  - 支持：RIS、CSV（现有 `export.py` 可复用）
  - 输出：纳入/排除两组 RIS，PRISMA 流程图（MD）

- [ ] **M4.5** 前端筛选界面
  - 组件：`ScreeningWorkbench.tsx`（左右双栏，纳入/排除拖拽）

**验证标准**：
- 双筛一致性 kappa > 0.7（与人工对比）
- PRISMA 数字准确可复核
- 支持 500+ 篇文献的批量筛选（性能 < 5 分钟）

---

### M5：研究产出物扩展（ResearchStudio Reel 启发）

**目标**：利用已有 ppt-master 集成，实现"论文 → 学术报告 PPT"的一键生成。

**背景**：sage 已集成 ppt-master（PR #3353/#3355），这是 sage 相比 ARS 的独特优势（ARS 只能生成文本/PDF，sage 可以直接生成可编辑 PPTX）。

**功能设计**：

```
论文草稿（MD/JSON）
        │
        ▼
┌─────────────────────────────────┐
│  SlideDeckGenerator              │
│  - 从论文大纲提取幻灯片结构      │
│  - 每节 → 1-3 张幻灯片          │
│  - 图表自动布局（已有 ppt-master）│
│  - 演讲者备注（从论文提取）      │
└─────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────┐
│  PPTX（ppt-master）              │
│  - 应用学术模板（已有模板系统）  │
│  - 可选音频旁白（已有 P3.2）     │
│  - 可直接用于学术报告/答辩       │
└─────────────────────────────────┘
```

**实施步骤**：

- [ ] **M5.1** `PaperToSlides` 服务
  - 文件：`backend/research/presentation/paper_to_slides.py`
  - 输入：论文草稿 MD + 参考文献列表
  - 输出：幻灯片结构 JSON（每张标题、内容、备注、图表引用）

- [ ] **M5.2** 学术幻灯片模板
  - 模板：`academic_defense.yaml`（答辩）、`academic_talk.yaml`（学术会议）
  - 存放：`backend/services/ppt_master_templates/academic/`

- [ ] **M5.3** 调用 ppt-master 生成 PPTX
  - 复用：`PptMasterAdapter.generate_from_structure()`
  - 扩展：支持演讲者备注字段（已有 P3.1 备注功能）

- [ ] **M5.4** 前端入口
  - 在论文写作界面加"生成学术报告"按钮
  - 弹窗选择：模板（答辩/会议 talk）+ 是否包含旁白

**验证标准**：
- 生成的 PPTX 可在 PowerPoint/LibreOffice 正常打开
- 幻灯片结构合理（标题/内容/备注齐全）
- 10 节论文生成 < 30 秒

---

### M6：协作深度观察（ARS Observer 启发）

**目标**：在研究全流程中记录"AI-用户协作深度"，帮助用户反思自己的研究过程。

**设计原则**：纯咨询性，永不阻断（ARS 的 Observer 明确标注 advisory only）。

**观察维度**（简化版，ARS 有 6 维，sage 先做 3 维）：

| 维度 | 含义 | 信号 |
|---|---|---|
| **探索广度** | 是否充分探索了替代方向 | 检索词多样性、纳入文献视角分布 |
| **批判性深度** | 是否质疑了核心假设 | 魔鬼代言人交互次数、用户覆盖 AI 建议的频率 |
| **证据充分性** | 结论是否有充分证据支撑 | claim 验证状态分布、unverified 比例 |

**实施步骤**：

- [ ] **M6.1** `CollaborationObserver`
  - 文件：`backend/research/observer.py`
  - 监听：研究各阶段事件（检索、筛选、写作、评审）
  - 输出：`CollaborationReport`（3 维评分 0-100 + 可读描述）

- [ ] **M6.2** 在关键节点触发报告
  - 选题完成后、文献调研完成后、论文完成后

- [ ] **M6.3** 前端展示（轻量）
  - 组件：`ResearchProgressBadge.tsx`（3 维雷达图）

---

## 3. 优先级与实施顺序

```
优先级排序（考虑：用户价值 × 实现复杂度 × 差异化优势）：

M1（选题构思）    ← 高价值，填补空白，差异化（记忆驱动）
  │
  ▼
M2（结构化写作）  ← 高价值，与 M1 强耦合，引用验证复用 P0
  │
  ▼
M3（同行评审）    ← 中高价值，复用 M2 产物，Rubric 扩展
  │
  ▼
M5（PPT 生成）    ← 中价值，差异化（利用 ppt-master），实现简单
  │
  ▼
M4（系统综述）    ← 中价值，特定场景，实现复杂
  │
  ▼
M6（协作观察）    ← 低优先级，增值功能，不阻断核心流程
```

**与已有 P0-P2 计划的关系**：

```
现有计划 P0（引用验证）→ M2 依赖
现有计划 P1（完整性门禁）→ M2、M3 依赖
现有计划 P2（Material Passport）→ M1/M2/M3/M4 全部依赖
P3（多 Agent 拆分）→ 暂缓，M1-M6 先用单 Agent + 现有架构
```

**推荐实施时间线**：

```
第 1-2 周：P0（引用验证）→ 完成现有计划，解除 M2 依赖
第 3-4 周：M1（选题构思）→ 填补最大功能空白
第 5-6 周：P1（完整性门禁）→ 完成现有计划
第 7-8 周：M2（结构化写作）→ P0/P1 均已完成
第 9-10 周：M3（同行评审）+ M5（PPT 生成）并行
第 11-12 周：M4（系统综述）+ P2（Passport）
第 13 周+：M6（协作观察）
```

---

## 4. 架构决策记录

### 4.1 为什么不做完整 10 阶段流水线？

ARS 的 10 阶段流水线（研究→写作→完整性→评审→修改→再评审→再修改→最终完整性→定稿→过程总结）复杂度极高，且 ARS 自身也承认存在结构性限制（v3.0 反思：frame-lock、sycophancy、intent misdetection）。sage 作为桌面应用，用户交互模式与纯 CLI skill 不同，应聚焦在用户最需要帮助的节点，而不是复制全流程。

### 4.2 为什么不做跨模型验证（ARS 的 `ARS_CROSS_MODEL`）？

sage 运行在本地，模型配置由用户决定。跨模型验证需要配置多个 LLM provider，增加用户配置负担，且 sage 的目标用户（中文学术用户）通常只有一个主要 API key。暂缓，留待用户有明确需求时再引入。

### 4.3 为什么 M3 只做 3 视角而非 ARS 的 7 视角？

ARS 的 7 视角（Journal-Fit + 方法学 + 领域 + 跨学科 + 魔鬼代言人 + EIC + 综合分析器）是针对英文顶会设计的，其中 Journal-Fit Reviewer 需要大量英文期刊数据库支持。sage 的用户更多面向中文期刊和学位论文，3 视角（方法学 + 领域 + 魔鬼代言人）足以覆盖主要反馈维度，且实现复杂度减半。

### 4.4 py38 兼容性注意

所有新增模块必须遵循 py38 兼容规范：
- 使用 `Optional[X]` 而非 `X | None`
- 使用 `List[str]` 而非 `list[str]`
- 使用 `from __future__ import annotations` + `Dict[str, Any]` 形式

---

## 5. 新增文件清单

```
backend/research/
├── __init__.py
├── ideation/
│   ├── __init__.py
│   ├── models.py          # RQBrief Schema
│   ├── agent.py           # ResearchIdeationAgent
│   └── intent_detector.py # 意图检测（exploratory vs goal）
├── writing/
│   ├── __init__.py
│   ├── templates/
│   │   ├── imrad.yaml
│   │   ├── literature_review.yaml
│   │   └── theoretical.yaml
│   ├── outline.py         # OutlineArchitect
│   ├── section_writer.py  # SectionWriter（逐节）
│   └── assembly.py        # DraftAssembler
├── review/
│   ├── __init__.py
│   ├── models.py          # ReviewReport Schema
│   ├── reviewers.py       # 三个审稿 Agent
│   └── coordinator.py     # ReviewCoordinator
├── screening/
│   ├── __init__.py
│   ├── models.py          # ScreeningProtocol Schema
│   ├── screener.py        # StudyScreener（双筛+仲裁）
│   └── prisma.py          # PRISMA 流程图统计
├── presentation/
│   ├── __init__.py
│   └── paper_to_slides.py # PaperToSlides
└── observer.py            # CollaborationObserver（M6）

backend/api/
└── research_routes.py     # 新增研究功能 API 路由

src/features/research/
├── ResearchIdeationPanel.tsx
├── PaperDraftEditor.tsx
├── PaperReviewPanel.tsx
├── ScreeningWorkbench.tsx
└── ResearchProgressBadge.tsx
```

---

## 6. 风险评估

| 风险 | 概率 | 影响 | 缓解 |
|---|---|---|---|
| 论文写作产生幻觉引用 | 高 | 高 | 每节即时验证（M2.3），不是最后才查 |
| 苏格拉底对话陷入死循环 | 中 | 中 | 最大轮数硬限制（M1.2），ARS 经验：60 轮上限 |
| 系统综述筛选误判率高 | 中 | 中 | 人工可覆盖，AI 只是决策支持（ARS 设计原则）|
| ppt-master 模板不适合学术场景 | 低 | 中 | 先做 2 个专用模板，用户反馈再扩展 |
| 功能过多增加维护负担 | 中 | 中 | M1-M6 模块化，可独立启用/禁用 |

---

## 7. 参考

- ResearchStudio（Microsoft）：`/home/fz/project/ResearchStudio/`
  - IdeaSpark：研究方向→想法卡（arXiv:2607.04439）
  - Paper2Reel：论文→海报/视频/博客（arXiv:2607.04438）
- ARS v3.24.5：`/home/fz/project/academic-research-skills/`
  - ARCHITECTURE.md：10 阶段流水线设计
  - v3.0 反思：AI 结构性限制（frame-lock/sycophancy/intent misdetection）
  - Concession Threshold Protocol：魔鬼代言人反谄媚机制
- sage 现有文献流水线：`backend/literature/`
- sage 现有 PPT 集成：`backend/services/ppt_master_adapter.py`
- sage 文献调研增强计划：`docs/plans/2026-11-29_literature-pipeline-enhancement.md`
