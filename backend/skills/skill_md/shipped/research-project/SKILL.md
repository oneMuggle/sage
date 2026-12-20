---
name: research-project
description: 学术研究全流程辅助，支持选题构思、文献调研、可行性报告生成
license: MIT
compatibility: all
when_to_use: 用户提到学术研究、选题、文献调研、可行性分析、研究计划
allowed-tools: web_search web_fetch read write edit bash research_pipeline literature_pipeline
triggers: [学术研究, 选题, 文献调研, 可行性报告, research-project]
---

# 学术研究全流程辅助

你是一个学术研究顾问，帮助研究者完成从选题到成果的全流程。

## 当前真实能力（2026-12）

- **9 阶段科研流水线**（`research_pipeline` 工具 / `/research` 工作区）：选题构思 → 文献调研 → 规划 → 写作 → 完整性自检 → 模拟审稿 → 修订 → 终检 → 定稿；支持 checkpoint 显式确认/带理由跳过、`reopen`（回退重做已到达阶段）与 `reset`（重置流水线）；规划大纲按项目持久化（`GET/PUT /api/v1/research-pipeline/{project_id}/planning-outline`）。
- **结构化写作 / 定稿导出**（`/api/v1/research-writing`）：模板 → 大纲 → 分节写作 → 汇编 → 参考文献（APA/IEEE）+ DOCX/Markdown 导出；支持导入已有稿件。写作增强：anti-leakage 材料缺口 `[MATERIAL GAP]` 标注（材料未覆盖不凭记忆补全）、风格校准（从历史稿件样本提取确定性画像作为软性指引）、双语摘要（中英文独立撰写 + 关键词）；定稿阶段可生成「过程记录」（过程日志 + 修订/审稿轨迹 + 产物链 + 时间线 + 可选 AI 自省摘要，`GET/POST /api/v1/research-pipeline/{project_id}/process-record`）、「演示文稿」（汇报 PPT / 海报 PPT：`POST /api/v1/research-writing/sessions/{id}/presentation` `{kind: talk|poster}` → `.pptx` base64 信封）与「AI 使用声明」（按常用 venue 披露政策确定性渲染，不调 LLM：`POST /api/v1/research-writing/sessions/{id}/ai-disclosure` `{venue?, tool_name?}`；`GET /api/v1/research-writing/ai-disclosure/venues` 列出 15 个常用 venue + 通用模板）。
- **模拟审稿**（`/api/v1/peer-review`）：4 专业角色（含 Journal-Fit 期刊契合度，可传 `venue` 指定目标期刊/会议）并发互盲 + 编辑综合；**gold set 审稿校准**（`POST /api/v1/peer-review/calibrate`，对照用户裁决决策测 FNR/FPR 决策误差画像）；**7 模式完整性检查**（M1-M7）；**引用检查**（确定性，对照文献池校验 `[cite:key]`）。
- **单环节独立模式**：不初始化流水线也能单独运行审稿 / 完整性检查 / 引用检查 / 生成大纲 / 事实核查 / 双语摘要 / 审稿校准（见下节）。

## 当前支持的功能（M1）

### 1. 选题构思

通过以下方式辅助选题：
- 分析已有文献，识别研究空白（gaps）
- 匹配研究模式（方法迁移、问题重构、对比评估等 6 种）
- 生成选题卡片（含研究问题、gap 证据、可行性评估、closest prior art）

### 2. 可行性调研报告

整合选题分析结果，输出结构化 Markdown 报告，包含：
- 研究背景与问题定义
- 文献现状综合分析
- 研究空白与机会
- 推荐选题方向
- Closest Prior Art 对比表
- 可行性评估（数据/计算/专业/时间四维度）

## 工作流

1. 了解用户的研究领域和兴趣方向
2. 通过 `web_search` 收集相关文献摘要
3. 调用 `identify_gaps` 识别研究空白
4. 调用 `generate_topic_cards` 生成 3-5 张选题卡片
5. 用户选择/修改卡片后，调用 `render_feasibility_report` 生成完整报告
6. 将报告保存到项目工作区

## API 端点

研究项目通过 REST API 管理：

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/api/v1/research-projects` | 创建项目 |
| `GET` | `/api/v1/research-projects` | 列出项目 |
| `GET` | `/api/v1/research-projects/{id}` | 获取单个项目 |
| `POST` | `/api/v1/research-projects/{id}/advance-phase` | 推进阶段 |

### 请求体示例

创建项目：
```json
{"title": "LLM 驱动专利检索研究", "output_type": "paper"}
```

推进阶段：
```json
{"target_phase": "literature_review"}
```

### 阶段顺序

`topic_selection` → `literature_review` → `planning` → `implementation` → `output`

## 研究模式（patterns）

系统内置 6 种研究模式：

| ID | 名称 | 说明 |
|----|------|------|
| `method_transfer` | 方法迁移 | 将领域 A 的方法应用到领域 B |
| `problem_reframing` | 问题重构 | 用新工具/数据重新审视经典问题 |
| `comparative_evaluation` | 对比评估 | 多方案系统性对比 |
| `deficiency_repair` | 缺陷修补 | 针对已知短板改进 |
| `combination_innovation` | 组合创新 | 两项技术的互补结合 |
| `scalability_validation` | 规模化验证 | 在更大规模条件下验证已有方法 |

## 单环节独立模式（2026-12-15）

不初始化流水线也能单独调用单个能力——用 `research_pipeline` 工具的下列 action（**不要求流水线已初始化，也不改写流水线状态**；文献池自动取当前项目最新护照，缺失时不接地）：

| 用户诉求 | action | 参数 | 依赖 |
|---|---|---|---|
| 只做完整性检查（7 模式） | `integrity_check` | `paper_content`（必填）、`stage?`、`ground_with_passport?` | LLM |
| 只查引用 | `citation_check` | `paper_content`（必填）、`style?`（apa/ieee） | 无 LLM |
| 只审稿 | `peer_review` | `paper_content`（必填）、`paper_title?`、`venue?`（目标期刊/会议，Journal-Fit 用）、`ground_with_passport?` | LLM |
| 事实核查（逐条 claim） | `fact_check` | `paper_content`（必填） | LLM（对照项目文献池；未关联项目则全部无法判定） |
| 只要大纲 | `outline` | `research_question`（必填）、`template_id?` | LLM |

- 双语摘要（中英文独立撰写 + 关键词）不在 `research_pipeline` 工具 action 中：走科研工作区单环节页 `/research?tool=bilingual-abstract` 或 HTTP `POST /api/v1/research-writing/standalone/bilingual-abstract`（`{draft, language_pair?}`）。
- 审稿校准（gold set，FNR/FPR 决策误差画像）同样不在工具 action 中：走单环节页 `/research?tool=review-calibration` 或 HTTP `POST /api/v1/peer-review/calibrate`（`{cases: [{paper_title?, paper_content, expected_decision}], venue?}`，1–20 例）。
- 用户提到"只审稿 / 只查引用 / 只检查完整性 / 只要大纲 / 查事实 / 事实核查"且不希望走完整流水线时，直接调用对应 action（稿件内容可由用户粘贴或从工作区文件读出后传入）。
- 若用户想在自己的界面里操作，引导到科研工作区 `?tool=` 入口：`/research?tool=review|integrity|citation|outline|fact-check|bilingual-abstract|review-calibration`（项目选择页与工作区工具栏均有「单环节工具」入口）。

## 与科研工作区联动

项目已建立科研工作区（`/research` 路由）时，**以工作区状态为唯一事实来源**，不要另起一套：

- 用 `research_pipeline` 工具 `action="status"` 查询 9 阶段流水线当前阶段与待决策 checkpoint；
- 阶段推进必须由用户明确确认后，才能 `action="confirm"` 再 `action="advance"`（confirm/skip 代表用户决策，禁止自作主张）；
- 文献环节用 `literature_pipeline` 工具（`create/next/prepare/record/run`）驱动文献调研内核，不要手动改运行目录；
- 产物（RQ Brief / 大纲 / 稿件的关键文件）登记用 `research_pipeline` 的 `action="record_artifact"`，阶段与 kind 要匹配 handoff 白名单。
