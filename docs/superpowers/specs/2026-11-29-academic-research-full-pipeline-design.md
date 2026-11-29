# 学术研究全流程系统设计

> 设计日期：2026-11-29  
> 状态：待实现

---

## 背景与目标

Sage 已具备文献调研流水线、Zotero 集成、编排引擎、项目工作区和 Skills 进化机制，但缺少统一的学术研究全流程支撑。本设计引入 `ResearchProject` 领域模型，将选题、调研、计划、实施、成果五个阶段串联为状态机驱动的统一实体，实现两条产出路径（论文/专利+软著）共享前期知识积累、后期分叉输出。

**目标用户：** 高校科研人员/研究生（论文为主）+ 企业研发工程师（专利/软著为主）

---

## 第一部分：领域模型与状态机

### ResearchProject 实体

新增模块：`backend/research_project/`

```
ResearchProject
├── id: uuid
├── title: str
├── output_type: enum[paper, patent, software_copyright, multi]
├── current_phase: enum[topic_selection, literature_review, planning, implementation, output]
├── workspace_id: fk → 现有项目工作区
├── knowledge_scope: 项目级向量存储分区 + 知识图谱子图
├── created_at / updated_at
└── phases[]: 各阶段状态记录
    ├── phase: enum
    ├── status: pending | active | completed | blocked
    ├── entered_at / completed_at
    └── artifacts[]: 该阶段产出物引用（文件路径或数据库 ID）
```

### 状态机规则

```
topic_selection → literature_review → planning → implementation → output
```

- 阶段严格顺序推进
- 允许跳回修改：回跳不重置后续阶段产出物，但标记后续阶段为 `needs_revalidation`
- 每个阶段完成时自动触发"阶段交付物"生成，人工确认后才进入下一阶段

### 存储

新增 `research_projects` 表（SQLite，与现有 `sessions`/`projects` 关联）。不重建领域模型，只扩展现有项目工作区体系。

---

## 第二部分：选题构思模块（topic_selection 阶段）

### 三阶段流水线

```
文献调研结果 → [Gap 识别器] → [模式匹配器] → [选题卡片生成]
```

> M1 阶段：选题模块依赖外部导入的文献（或快速调研），不强制前置完整调研阶段。

### Gap 识别器

基于文献调研产出物（或用户导入的文献集合）：

- **主题聚类：** 将文献按研究主题自动聚类，发现各主题的密度分布
- **矛盾检测：** 识别"文献 A 认为 X，但文献 B 在 Y 条件下得到相反结论"
- **空白标注：** 找出"高被引领域但近 3 年文献稀疏"的交叉区域
- **输出：** 结构化 `ResearchGap` 列表，每个 gap 附支撑文献引用

### 模式库（8-12 种，初期 6 种）

| 模式 | 触发条件 | 示例 |
|---|---|---|
| 方法迁移 | 某方法在领域 A 成熟，领域 B 空白 | "将 LLM agent 引入专利检索" |
| 问题重构 | 老问题有新工具/新数据 | "用向量检索重新审视文献综述" |
| 对比评估 | 多方案无系统对比 | "A vs B 在场景 C 下的性能对比" |
| 缺陷修补 | 现有方案有已知短板 | "解决 X 方法在 Y 条件下的退化" |
| 组合创新 | 两个独立技术有互补性 | "结合 A 的精度 + B 的速度" |
| 规模化验证 | 方法有效但未在大规模验证 | "X 方法在 Y 数据集上的扩展性" |

### 选题卡片结构

```
TopicCard
├── title: str
├── research_question: str
├── gap_evidence: [文献引用 + 具体论据]
├── matched_pattern: enum + 匹配理由
├── feasibility: {data_access, compute, expertise, time}
├── closest_prior_art: [最近似相关工作 + 差异点]
└── risk_notes: str
```

### 人工决策点

系统生成 3-5 张候选卡片，研究者选择/修改后才确认选题，不自动决定。

---

## 第三部分：文献调研增强（literature_review 阶段）

### 现有流水线扩展

| 能力 | 现状 | M1 增强 |
|---|---|---|
| 数据源 | CNKI 为主（站点策略驱动） | 增加 arXiv、Semantic Scholar 适配器（复用 `SiteProfile` 机制） |
| 筛选 | 无系统化筛选 | 加入 PRISMA 式纳入/排除标准，`sr-screener` 逻辑移植 |
| 主题综合 | claims 提取 + rubric 评分 | 新增"主题综合"层：按聚类组织 findings，生成每个主题的关键论断 + 支撑文献 |
| 知识沉淀 | 向量存储 + 知识图谱（wiki 系统） | 项目级分区：文献调研产出自动注入 `ResearchProject.knowledge_scope`，选题模块直接读取 |

### M1 交付物：可行性调研报告

调研阶段完成后自动生成，结构：

```markdown
# 可行性调研报告

## 研究背景与问题定义
（从选题卡片继承）

## 文献现状综合分析
（按主题聚类组织，每节含关键论断+引用）

## 研究空白与机会
（gap 分析结果，附证据链）

## 推荐选题方向
（确认的选题卡片内容展开）

## Closest Prior Art 对比表
（差异点明确标注）

## 可行性评估
（资源/数据/技术/时间四维度）
```

报告生成后人工审阅确认，确认后调研阶段标记完成，进入计划阶段（M2 实现）。

---

## 技术架构

### 模块位置

```
backend/
├── research_project/          ← 新增
│   ├── models.py              # ResearchProject + Phase 模型
│   ├── state_machine.py       # 阶段状态机
│   ├── topic_selection.py     # Gap 识别 + 模式匹配
│   ├── feasibility_report.py  # 报告生成
│   └── store.py               # SQLite 持久化
├── literature/                ← 已有，扩展
│   ├── pipeline/phases.py     # 新增 PRISMA 筛选阶段
│   ├── export.py              # 新增主题综合导出
│   └── adapters/              ← 新增 arXiv/Semantic Scholar 适配器
└── skills/builtin/shipped/
    └── research-project/      ← 新增 SKILL.md 模板
```

### 复用现有组件

| 现有组件 | 复用方式 |
|---|---|
| `backend/literature/` | 文献调研阶段直接使用，扩展适配器和筛选 |
| `backend/wiki/vectorstore.py` | 项目级向量分区（通过 `scope` 参数隔离） |
| `backend/orchestration/planner.py` | M2 计划阶段的任务 DAG 生成 |
| `backend/services/project_bootstrap.py` | 研究项目初始化时复用项目工作区绑定 |
| `backend/zotero/` | 文献管理集成，参考文献导入 |

### M1 不包含

- 计划/实施/成果阶段的逻辑实现（预留接口和状态机占位）
- 专利/软著产出路径的具体模板
- 多数据源爬虫的全量实现（先完成适配器接口 + arXiv/Semantic Scholar 两个优先源）
- 前端 UI 实现（M1 通过对话式交互 + Markdown 报告交付）

---

## 风险评估

| 风险 | 缓解措施 |
|---|---|
| arXiv/Semantic Scholar 适配器受网络/反爬限制 | 复用 `SiteProfile` 的故障恢复机制，提供手动导入兜底 |
| Gap 识别质量依赖文献覆盖度 | M1 允许用户导入外部文献集合（BibTeX/RIS）补充 |
| 选题模式库初期覆盖有限 | 模式库设计为可扩展 YAML 配置，不硬编码 |

---

## 后续里程碑（规划，M1 不实现）

- **M2：** 计划编写阶段 — 研究计划自动生成（任务 DAG、里程碑分解、资源分配）
- **M3：** 实施阶段 — 实验追踪、agent 辅助执行、结果自动归档
- **M4：** 成果阶段 — 论文初稿生成（参考 academic-research-skills 12-agent 架构）、专利披露（接入 patent-disclosure-skill）、软著材料生成
- **M5：** 成果传播 — 海报/视频/博客生成（参考 ResearchStudio-Reel）
