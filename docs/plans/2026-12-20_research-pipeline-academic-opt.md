# Sage 科研流水线对标优化建议（参考 /home/fz/project/academic）

> 日期：2026-12-20
> 性质：方案/建议文档（尚未实施；实施时按里程碑勾选 `[x]`）
> 参考项目：`/home/fz/project/academic/` 下 6 个项目
> 对标基线：sage 当前 9 阶段科研流水线（`backend/research_pipeline|research_writing|research_ideation|research_project|literature|peer_review|revision_coach`）

---

## 1. 背景与目标

`/home/fz/project/academic` 下有 6 个与科研流水线相关的开源项目，本次逐一调研后与 sage 现有科研流水线做逐机制对照，产出「参考优化建议」：

| 项目 | 定位 | 对 sage 的参考价值 |
|---|---|---|
| `academic-research-skills`（ARS v3.24.5） | Claude Code 学术全流程 skill 套件（research→write→integrity→review→revise→finalize） | 机制最密：7-mode 完整性门、三层引用锚点 + claim audit、校准与声明上限制度、修订防漂移、sr-screener 双盲筛选 |
| `paper-orchestra`（Google Cloud AI Research） | 论文写作多智能体（Outline/LitReview/Section/Refine/Plotting） | 评审→修订评分门控循环、anti-inflation rubric、SxS 成对评测、citation F1（P0/P1）、LaTeX 编译链 |
| `ResearchStudio`（Microsoft） | IdeaSpark（预写作 idea card）+ Reel（post-paper 产物） | Scoop-Check 四轴新颖性核验、method_lineage 年龄带树、15 pattern taxonomy、quality contract（request/receipt）、measured-fill 版式循环 |
| `storm`（Stanford） | STORM/Co-STORM 预写作调研与多视角提问 | 视角引导提问、writer↔expert 模拟对话（历史压缩协议）、moderator 未用证据出题、KB mind map |
| `nature-skills`（24 skills） | 投稿级润色/绘图/审稿/返修/文献管线 | 科研图脚本化 QA 门（字号/对齐/碰撞/colormap）、terminology ledger + consistency sweep、router+manifest skill 分层 |
| `patent-disclosure-skill` | 中国专利交底/检索/解读/审查答复 | 多版本并存（时间戳文件不覆盖）+ 修订对话记录 + 合并/纠正摘要留档、三态门禁 |

**目标**：找出 sage 尚未具备、但在参考项目中已被验证的价值机制，按 P0/P1/P2 给出可落地建议（含落点文件与验收方式），避免与 sage 已有能力重复建设。

---

## 2. sage 现状（已有能力，不重复建设）

已核对代码后确认 sage 已具备以下机制（参考项目中同名的部分**不再建议**）：

- **9 阶段状态机**（IDEATION→LITERATURE→PLANNING→WRITING→PRE_INTEGRITY→REVIEW→REVISION→POST_INTEGRITY→FINALIZE）+ 显式 checkpoint + mandatory 阶段 + reopen/reset + 产物链 handoff 白名单 + 流水线护照（哈希链续接）。
- **文献内核**：site profile 声明式检索、五条发布契约（request_id/stage/输入 sha256/输出边界/幂等重放）、8 个确定性校验器、有界恢复 + `completed_degraded` 五标记降级、claims 账本、Tier-0 字段级书目比对、外部元数据 2-of-3、PRISMA 确定性筛选、passport v2、全文 FTS5+BM25+RRF。
- **写作**：分节写作 + 引用白名单 `[cite:key]` + 未知 key 硬门禁、anti-leakage（`[MATERIAL GAP]`）、风格校准（确定性画像）、双语摘要、写作质量检查（advisory：铺垫开场/空泛词/元话语/强断言无引用/材料缺口）、agentic writing（opt-in）。
- **完整性门**：7-mode M1–M7（对标 ARS 同为 Lu et al. 清单）+ 严格 JSON 协议 + 确定性引用接地（PASS/FAIL/SUSPECTED 三值）。
- **审稿**：4 角色互盲（methodology/domain/devil's advocate/Journal-Fit）、证据绑定 + 未绑定降级 + 决策 clamp、审稿校准（FNR/FPR，阈值 FNR<0.15 FPR<0.10，gold 隔离）。
- **修订**：唯一命中 patch 应用、确定性 delta、R&R 追溯矩阵、证据复验、最多 2 轮。
- **定稿**：APA/IEEE 引文、DOCX/MD、过程记录（+可选 LLM 自省）、演示文稿（talk/poster PPTX）、AI 使用声明（15 venue + generic）。
- **评测**：10 类 49 例确定性 benchmark + agentic eval（fake/real）。
- **选题**：苏格拉底 RQ Brief、可证伪性结构检查（含重言式负控检测、承重变量具名检查）、naive baseline、三轴评分逐字证据接地、种子文献真实性核验。
- **工具面**：`research_pipeline`/`literature_pipeline` 一等工具、单环节独立模式、`AgentExecutor` 接缝 + workflow 脚本（通用编排层）。

---

## 3. 优化建议（按优先级）

每条格式：**借鉴来源** → **sage 现状缺口** → **建议** → **落点** → **验收**。

### P0（建议优先实施：高风险缺口 + 契合 sage 确定性风格 + 改造成本可控）

#### P0-1 选题新颖性核验（Scoop Check）+ 查询角色化发现

- **借鉴来源**：ResearchStudio `skills/scoop_check`（四轴新颖性拆解 problem framing / core mechanism / key insight / application domain → 检索去重 → overlap 0–4 triage → top 3–7 深读 → level 5–1 映射，overall 取最差值 → 一句 delta）；`references/intent-recognition.md`（四角色查询：broad-domain / method-signature / most-similar-problem / escape-mechanism）；IdeaSpark 双通道碰撞检索（signature@10mo + alias@48mo）；`paper_search`（6 源并发去重）。
- **sage 现状缺口**：`research_ideation/literature_verify.py` 只核验用户已提到的种子文献，没有「主动查重新颖性」环节；`literature/verify.py` 里的 Crossref/OpenAlex/S2/Unpaywall 客户端只用于元数据核验，不做发现。
- **建议**：
  1. 新增 `NoveltyReport` 产物：LLM 把 RQ Brief 拆成四轴 + 生成 `signature_terms`（3–5 条机制词）与 `alias_terms`（2–4 条他社区叫法）；用 verify.py 已有客户端 + arXiv/OpenReview 多源检索去重；双通道时间窗（signature 近 10 月、alias 近 48 月，可配）；确定性 triage 分级与 overall 取最差；输出最接近先验 + 分歧轴 + 一句话 delta。
  2. 接入 IDEATION 阶段（质量门禁卡片展示；先 advisory，`literature_run` 护照可用时升级 blocking）；`signature_terms` 持久化进 RQ Brief，供 REVIEW 阶段审稿人核对新颖性。
  3. 确定性部分（去重、时间窗过滤、level 映射、overlap 聚合）纯函数，加 benchmark 用例。
- **落点**：`backend/research_ideation/novelty_check.py`（新）、`backend/research_ideation/quality_gate.py`、`backend/literature/verify.py`（复用客户端）、`benchmark_cases.json` 新类 `novelty_check`。
- **验收**：benchmark 新类 ≥4 例；IDEATION 前端展示核验卡片；无 LLM/网络时 graceful 降级为 `unverified`。

#### P0-2 Claim 级引用审计（三层锚点 + 严格 finalizer）

- **借鉴来源**：ARS 三层引用发射（`[cite]` + `anchor ∈ {quote,page,section,paragraph,none}`，quote ≤25 词）+ 信任链 frontmatter（source_acquired / verified_against_original / method 枚举 / description_source）+ 5-cell 风险矩阵；`claim_audit_pipeline`（verdict ∈ SUPPORTED/UNSUPPORTED/AMBIGUOUS/RETRIEVAL_FAILED + `defect_stage` + `ref_retrieval_method`）；8 行 finalizer → 5 类 HIGH-WARN + FINALIZE REFUSE；`uncited_assertions` 确定性检测（实证动词 showed/demonstrated/proved + 模糊量词 + 无 ref marker）；分层采样（100% HIGH-IMPACT claim + 10% 哨兵 min3/max10）；25-tuple gold set FNR<0.15 / FPR<0.10。
- **sage 现状缺口**：`research_pipeline/fact_check.py` 已有 4 verdict（supported/partially_supported/unsupported/unverifiable）但 ① 只允许引用 `paper_key`，无 quote/page 锚点 ② 是 standalone 工具，未接入流水线 PRE/POST 或 FINALIZE 门 ③ 无 defect_stage / 检索失败分类 ④ 无 uncited assertion 扫描 ⑤ 固定最多 20 条，无风险分层采样 ⑥ 无 gold set 校准。
- **建议**：
  1. verdict 扩展 `defect_stage`（source_description / metadata / citation_anchor / synthesis_overclaim / negative_constraint_violation）与 `ref_retrieval_method`（not_attempted / not_found / failed）两个枚举字段（JSON 向后兼容）。
  2. 新增确定性 `scan_uncited_assertions(draft)`：实证动词 + 模糊量词 + 无 `[cite:key]` → advisory（违反已有硬约束时升级）。
  3. 采样器：高影响 claim（含数值/因果词/headline 句）100% + 其余 10% 哨兵（min 3 / max 10）。
  4. 接入流水线：作为 PRE_INTEGRITY 的补充段或独立 `claim_audit` artifact；unsupported 且缺陷属 `defect_stage=source_description/synthesis_overclaim` → FINALIZE 阻断（对齐 ARS REFUSE 语义）；`retrieval=not_found` → 不可静默通过。
  5. 引用锚点轻量方案：写作时保留 `[cite:key]` 语法不变，导出时由 claim→source 映射表附带 locator（page/quote），审计时要求证据可回到原文片段。
  6. benchmark 新类 `claim_audit`（含 supported/unsupported/overclaim/fabricated 样例），若有 gold set 则挂 FNR/FPR 阈值。
- **落点**：`backend/research_pipeline/fact_check.py`、`backend/research_pipeline/standalone_fact_check.py`、`backend/research_pipeline/router.py`、`backend/research_writing/references.py`、`benchmark_cases.json`。
- **验收**：fact_check 向后兼容旧字段；新 finalizer 纯函数有单测；benchmark 新类通过；FINALIZE 阻断路径有 e2e/单测。

#### P0-3 修订防漂移三件套（claim-strength ladder + token 守恒 + 漂移处置）

- **借鉴来源**：ARS `claim_strength_ladder.md`（is consistent with < is associated with < predicts < contributes to < affects < causes/demonstrates/proves；**双向**不得静默移动；7 类 move / 4 类 non-move 清单）+ `claim_strength_drift_disposition.py`（STRENGTH-DRIFTED → restore / authorize_with_reason / pause，hash 绑定 sidecar）+ `check_revision_token_conservation.py`（数字与引用 token 守恒）；PaperOrchestra 修订前后评分门控（Overall 下降或子轴 drop>gain → REJECT 回滚，worklog 记录前后分数）。
- **sage 现状缺口**：R&R 矩阵只复验「patch 是否生效 / finding 是否仍在」，没有检查修订是否**悄悄改了断言强度、改动了数字或引用**（削弱与增强都算漂移）。
- **建议**：
  1. 新增 `revision_coach/drift.py` 纯函数：
     - `check_token_conservation(old_draft, new_draft)`：抽取数值 token（含单位/百分比）与 `[cite:key]` token，输出增/删清单；
     - `detect_claim_strength_drift(old_draft, new_draft)`：按 ladder 词表 + difflib 句对齐，标记 up/down/hedge 丢失/删 caveat；
     - 输出 `DriftFinding[]`，确定性、无 LLM。
  2. 处置协议：`restore`（自动生成回退 patch）/ `authorize_with_reason`（理由写入 revision delta）/ `pause`；处置记录随 delta 落盘并绑定哈希。
  3. R&R 矩阵增 drift 列；POST_INTEGRITY 消费未处置 drift 作为 advisory（可配升级 blocking）。
- **落点**：`backend/revision_coach/drift.py`（新）、`backend/revision_coach/rr_matrix.py`、`backend/revision_coach/router.py`、前端 `RrMatrixPanel.tsx`、`benchmark_cases.json` 新类 `revision_drift`。
- **验收**：benchmark 新类 ≥4 例（升级/降级/数字改动/引用增删）；修订轮里 drift 处置闭环可测。

#### P0-4 完整性门升级（4 值判定 + POST 零容忍 + override 留档）

- **借鉴来源**：ARS 7-mode 协议——verdict 四值 `CLEAR / SUSPECTED / INSUFFICIENT EVIDENCE / NOT APPLICABLE`；Stage 2.5 阻断规则（SUSPECTED 阻断，M4 例外只 flag；M1/3/5/6 的 INSUFFICIENT 必须用户补日志）；用户三选项含 **Override with reasoning**（理由写入 Stage 6 日志）；Stage 4.5 **零容忍、从头重跑**，2.5 的 SUSPECTED 必须 CLEAR / NA / 有理由 override；Stage 6 输出 Failure Mode Audit Log；「任何配置不能静默关闭」。
- **sage 现状缺口**：`integrity_modes.py` 三值 PASS/FAIL/SUSPECTED，且 `passed` 允许 SUSPECTED 带人工审核通过——但**没有结构化的人工裁定/理由留档**；PRE/POST 用同一规则，POST 未做零容忍与「PRE 遗留项必须收敛」检查。
- **建议**：
  1. 增 `ModeVerdict.INSUFFICIENT_EVIDENCE`（M1/M3/M5/M6 缺运行日志时为该值，需用户补材料；M2/M4/M7 可带警告继续）。
  2. 待人工裁定清单：SUSPECTED/INSUFFICIENT 逐条需显式选择（fix / override_with_reason / accept_insufficient），理由落 `integrity_report` + checkpoint 备注 + process_record；未处置不视为通过。
  3. POST_INTEGRITY 模式：零容忍（SUSPECTED 亦阻断）+ 必须逐条复检 PRE 阶段 SUSPECTED 的收敛状态。
  4. process_record 增「Failure Mode Audit Log」小节（现有 process_record 框架扩展一节）。
- **落点**：`backend/research_pipeline/integrity_modes.py`、`backend/research_pipeline/router.py`、`backend/research_pipeline/process_record.py`、前端 `IntegrityCheckPanel.tsx`、`benchmark_cases.json`（integrity_verdict 类扩容）。
- **验收**：4 值解析严格 JSON 单测；override 留档进过程记录；POST 零容忍路径有 benchmark 例。

---

### P1（机制增强）

#### P1-1 审稿体系升级（严重度 grounding + 校准 full 协议）

- **借鉴来源**：ARS reviewer——severity grounding risk（每条 weakness 须声明依据：稿件内证据 / 外部规范并给出处 / 无依据；分类器只判「是否提供了 grounding」，**禁止**用模型记忆猜规范正确性）；校准 full 协议（5–20 篇 gold、3/5 replicate 多数投票、bootstrap 区间、状态纪律 NOT_CALIBRATED / PROFILE_MEASURED、执行拓扑 hash、gold 标签永不见审稿上下文）；Sprint Contract（先盲提交评分计划再打分）；跨模型 ≥2 judge 家族。
- **sage 现状缺口**：有证据绑定降级与 FNR/FPR 校准，但校准是单轮无 replicate/bootstrap/状态字段；无 severity grounding 检查。
- **建议**：① 校准接口加 `replicates`（默认 1，full 模式 3/5）+ bootstrap 区间 + `calibration_status` 字段；② 审稿输出加 `grounding` 字段，确定性规则：无 grounding 的 CRITICAL/MAJOR 降级（复用现有「未绑定证据降级」思路）；③ 预承诺 scoring plan 作为 opt-in（先出维度与 failure conditions 再打分）。
- **落点**：`backend/peer_review/reviewers.py|calibration.py|models.py`、前端 `ReviewCalibrationTool.tsx`。
- **验收**：校准结果含 replicate 聚合与区间；grounding 缺失降级进 benchmark。

#### P1-2 PRISMA 升级为双人盲筛 QC（sr-screener 式）

- **借鉴来源**：`sr-screener`——pilot 对团队自标；双 reviewer 独立盲筛 + 第三裁定；信度三报（po / Cohen's kappa / PABAK，极端 prevalence 并报）；随机排除样 ≥20（默认 100，seed 可复现）强制 QC 重查 + near-miss 关键词组；amendment log；**无静默默认**（失败调用/缺字段留 pending 绝不填 exclude）；overrides 保留 `pre_override`；输出 `{id,d,code,why≤15 词}`。
- **sage 现状缺口**：`literature/screening.py` 是确定性单遍关键词筛选 + 人工覆盖；适合快筛但缺系统综述信度体系。
- **建议**：新增 opt-in `dual_screen` 流程（同记录两次独立判定 → 一致定案 / 不一致待裁定；产出 kappa/PABAK/po；随机 QC 复核清单 + near-miss 提示）；`decisions` 记录保留 pre_override；PRISMA panel 前端加信度一节。成本双倍 → 仅系统综述模式开启。
- **落点**：`backend/literature/screening.py`（或新 `dual_screen.py`）、`backend/literature/router.py`、前端 `PrismaPanel.tsx`。
- **验收**：kappa/PABAK 纯函数单测；不一致分流行程；pre_override 字段。

#### P1-3 引用存在性门补强（四索引 + 三值 + 缓存 + gold set）

- **借鉴来源**：ARS 四索引（S2 + OpenAlex + Crossref + arXiv）、DOI 标题相似度 ≥0.70 否则 `DOI_MISMATCH`、`lookup_verified` 三值（`false` 仅限 ID-keyed unmatched，title-only unmatched 记 `unresolvable`）、SQLite 缓存 90 天 TTL + 过期 advisory、51 tuple gold set（accuracy ≥0.90 / per-class ≥0.85）。
- **sage 现状缺口**：`literature/verify.py` 已有 Crossref/OpenAlex/S2/Unpaywall 与 2-of-3 + Tier-0，但无 arXiv、无缓存、无三值语义与 gold set 门。
- **建议**：加 arXiv 客户端 + 本地 TTL 缓存；verify 输出规范化三值（verified / unresolvable / fabricated）+ DOI 标题相似度门；benchmark 增 `citation_verification` 类（三分类 gold 样例）。
- **落点**：`backend/literature/verify.py`、`benchmark_cases.json`。
- **验收**：三值枚举单测 + gold 类通过；离线缓存命中路径有测。

#### P1-4 选题门禁 IdeaSpark 化（契约字段 + 方法谱系 + pattern 库）

- **借鉴来源**：IdeaSpark——`bottleneck_statement`（≥2 篇 lit_table paper 内联、只写失败机制不写解法）；`method_lineage` 年龄带树（0-2/2-4/4-8/8-16/>16y，检测「把旧法当创新」）；15 个 ideation pattern + 31 子 pattern 库（1,947 篇 ICLR/ICML/NeurIPS 归纳）+ anti-patterns（仅审计用，防生成端先验污染）；`user_direction/excluded_direction` 原样 span + disposition（adopted/departed + 理由）；falsification 具名承重变量 + 非重言式负控（**sage 已有**）。
- **sage 现状缺口**：RQBrief 有 falsification/naive baseline/三轴接地，但缺 bottleneck 契约、方法谱系、pattern 候选库、用户方向留存。
- **建议**：① RQBrief 增 `bottleneck_statement`（结构检查：引用 ≥2 文献池 paper、problem-level）、`method_lineage`（年龄带 + 祖先节点）、`user_direction`/`excluded_direction`（verbatim 校验命中会话原文，复用 `_is_grounded` 思路）与 `user_direction_disposition`；② 质量门禁加「旧法重提」提示（命中 >16y 祖先）；③ 把 15 pattern 的 Definition/Operational signature/When to apply 做成 lean 版 skill 资源文件（先 15 条，不做 31 子簇）供 ideation 对话候选生成。
- **落点**：`backend/research_ideation/models.py|quality_gate.py|agent.py`、`backend/skills/skill_md/shipped/research-ideation/`。
- **验收**：新字段门禁单测 + benchmark `ideation_contract` 例；verbatim span 校验复用语料接地函数。

#### P1-5 写作规则库扩充（overclaim / AI-slop / consistency sweep）

- **借鉴来源**：nature-polishing `style-guardrails.md`（超声称清单 prove/conclusively/unprecedented/best/superior/first + 安全替换；默认避免 em dash）；ARS `writing_quality_check.md`（25 个 AI-slop 高频词 delve/tapestry/pivotal/robust/paradigm/synergy/holistic…；开场废话 12 条；Rule of Three / 同义词轮换 / 二元对比）；nature-shared `consistency-sweep`（术语组变体、同一数值不同精度、等价单位、自指/标准差写法 → 脚本 warning）。
- **sage 现状缺口**：`research_writing/quality_check.py` 已有铺垫开场/空泛词/元话语/强断言无引用/材料缺口，词表与维度较少，无全局一致性扫描。
- **建议**：扩词表（overclaim 中英 + AI-slop 25 词 + em dash 计数）；新增确定性 `consistency_sweep`：数值 token 归一比对（同一数值不同写法/精度）、术语变体（大小写/连字符/缩写）、等价单位；结果并入现有 advisory quality report 结构；术语表（terminology ledger）作为写作会话级产物可后补。
- **落点**：`backend/research_writing/quality_check.py`、`benchmark_cases.json`（writing_quality 类扩容）。
- **验收**：新规则各 ≥1 benchmark 例；零 LLM 纯函数。

#### P1-6 导出统一（CSL/citeproc + LaTeX）

- **借鉴来源**：ARS finalize（MD/DOCX/LaTeX/PDF + formatter REFUSE 规则 + 15 venue 披露库）；PaperOrchestra LaTeX 链（pdflatex→bibtex→pdflatex×2、模板 + guidelines.md）；nature-paper2word（OMML 公式/三线表/CSL 文引）。
- **sage 现状缺口**：主写作 APA/IEEE + DOCX/MD（PDF 走打印）；文献内核 GB/T 7714 + BibTeX；无 LaTeX 导出、无 CSL 引擎。
- **建议**：引文渲染统一走 CSL（citeproc-py 或 pandoc `--citeproc`），覆盖 GB/T 7714、APA、IEEE 及常用 venue；新增 LaTeX 导出（Markdown→pandoc→.tex + references.bib；本机有 TeX 时可服务端编译，否则输出源码包）；模板目录与演示文稿共用。
- **落点**：`backend/research_writing/references.py|docx_export.py`、新增 `latex_export.py`。
- **验收**：三种引文样式快照测试；LaTeX 导出产物可编译（有 TeX 环境时）。

---

### P2（后续增强）

#### P2-1 编排补强（文献 run 锁 / LLM 步骤自动执行 / 池统一 / 双项目抽象收口）

- **来源**：ARS passport 的 `fcntl.flock` 锁 + JCS 哈希；ResearchStudio quality contract（request.json → result.json → receipt.json，输入/prompt 哈希绑定，核心改动使相关检查失效）；sage 自身 deferred（agent-bridge 计划批次 4/5）。
- **建议**：① 文献 run 加 `run.lock`（182 文档自认缺）；② literature `next_step` 的 llm_step 接入 durable job/AgentExecutor 后台自动执行（替代手工「在对话中执行」）；③ 学术调研来源/事实池统一协议；④ `research_project` 6 阶段与 `research_pipeline` 9 阶段统一收口、规划大纲贯通到 `OutlineArchitect`；⑤ literature kernel 补 receipt/失效传播（现有五契约已具备 request_id/sha256 骨架）。

#### P2-2 评测体系升级（held-out 测量契约 + 真实质量指标）

- **来源**：ARS held-out 测量契约 1.1（≥2 judge 家族、≥2 replicate、预注册 rubric sha256、raw 与裁定并列、agreement 重算、NOT_RUN 一等公民）+ capability matrix（Maximum licensed claim 声明上限）；PaperOrchestra autoraters（anti-inflation rubric：基线引用数硬帽/penalties；SxS 正反两序成对评测；citation F1 分 P0/P1）。
- **建议**：① benchmark 增 live-LLM 测量套件（独立于 49 例确定性门禁，结果带测量信封）；② agentic writing eval 接入 citation F1（P0 必须引用 = baseline/dataset/metric）；③ 新增 SxS 成对评测脚本；④ 写一份 capability matrix（每个机制标注证据等级与可声明上限）。

#### P2-3 STORM 视角引导提问 → deep-research/ideation

- **来源**：`persona_generator`（从相似主题 TOC 归纳多视角 persona）、`knowledge_curation`（writer↔expert 模拟对话：一次一问、近 4 轮全文 + 旧轮只留问题的历史压缩、总 2500 词上限）、Co-STORM moderator（从未被引用但相关 snippet 打分出题）、KB mind map + 引用全局重编号。
- **建议**：把「视角 persona 生成 + 证据压缩对话 + 未用证据出题」做成 deep-research job 检索规划阶段的可选增强；不另起系统。

#### P2-4 多产物一致性 + measured-fill（Reel / nature-figure）

- **来源**：Reel `paper2assets`（9 段 paper_spec、figures.json 稳定 id + evidence 置信度、manifest 哈希、幂等缓存）、paper2poster measured-fill（渲染实测 fullRatio 分档 OVERFLOW>1.10 / SPILLAGE 1.0–1.10 / FULL 0.90–1.00 / SPARSE 0.70–0.90 / EMPTY<0.70 + pack 预检）、`content_alignment.json` 跨产物对齐、blog `check --strict`；nature-figure 脚本 QA（validate_figure 静态规则：字号 <5 pt FAIL、jet/rainbow colormap FAIL、可编辑文本、矢量导出；audit_pdf_text 实测字号；audit_panel_alignment 1.5 pt；audit_figure_collisions）；ARS VLM 图验证 10 点 + figure_table_trace 6 必填 key 正反双向核对。
- **建议**：① 论文图表登记账本（简化 figure_table_trace：source_data/transformation/caption_claim/supported_claims/limitations + 确定性正反核对）；② 演示文稿生成后加实测 QA（python-pptx 测文本框溢出/字号）；③ 若未来接绘图，采纳 nature-figure 静态规则子集。

#### P2-5 文稿多版本并存 + 修订对话记录（专利 skill）

- **来源**：patent-disclosure-skill（时间戳新文件永不默认覆盖；固定 `修订对话记录.md`；交付必含「合并/纠正摘要（留档）」；三态门禁 过/带疑点过/不过；D1 锁定与区别特征表）。
- **建议**：若 sage 写作会话需要多轮改稿留痕，可借「时间戳版本 + 修订日志 + 摘要留档」模式（当前 revision delta + R&R 矩阵已覆盖部分）。

#### P2-6 Skill 层 router+manifest 分层（nature-skills）

- **来源**：SKILL.md 仅做路由（读 manifest → 4 轴检测 → 只加载命中 fragment → 按需 references 带触发条件）。
- **建议**：sage shipped skills（cnki-research、paper-writing 等长 prompt）可用 manifest 分层瘦身，降低上下文占用。

#### P2-7 专利线可选扩展

- 如需在科研流水线外扩专利交底/检索/解读能力，`patent-disclosure-skill` 的子技能拆分（交底/申请/检索/解读/对照表/OA 答复）与查新两轮召回 + D1 三态门禁可直接作设计蓝本。

---

## 4. 不建议照搬的部分（边界）

- ARS 的 100+ 个 `check_*.py` + 内容哈希锁 + 66-mutation 工程的完整纪律体系——sage 规模与迭代节奏不匹配，仅取少量关键契约（如 gold set、状态纪律）。
- 15 pattern + 31 子 pattern 全量语料库——先做 lean 版 15 条。
- VLM 图审全流程重写 / Co-STORM 全量复刻——成本高，按 P2 择要吸收。
- ARS 的 35 mode / 5 skill 细粒度 mode 体系——sage 已有阶段 + 单环节模型，不扩 mode。

---

## 5. 实施步骤（建议批次）

- [x] **M1（P0 批次）**：P0-4 完整性门升级（改动最小、安全收益最大）→ P0-3 修订防漂移（纯函数）→ P0-2 claim 级引用审计 → P0-1 新颖性核验（2026-12-20 已实施，见 §8）
- [x] **M2（P1 批次）**：P1-1 审稿升级 → P1-3 引用存在性门 → P1-5 写作规则库 → P1-2 PRISMA 双筛 → P1-4 选题门禁 → P1-6 导出统一（2026-12-21 已实施，见 §9）
- [x] **M3（P2 批次）**：按需择取 P2-1（编排）→ P2-2（评测）→ P2-3（STORM）→ P2-4（多产物/图表）→ P2-5/6；P2-7 专利线不做（2026-12-21 已实施，见 §10）
- 每项均附 benchmark 新类，确保全部走「确定性门禁 + 有标签样例」的既有评测轨道（`backend/research_pipeline/benchmark.py` + `benchmark_cases.json`），并同步 main / release/win7 双分支。

## 6. 风险评估与依赖

- **依赖 LLM/网络的机制**（新颖性核验、claim audit 判定、双人双筛）：必须保持「无 LLM/网络 → 显式降级状态而非静默默认」的 sage 既有口径（unverified / pending / unavailable）。
- **对现有行为的影响**：P0-2/P0-4 会新增 FINALIZE/POST_INTEGRITY 阻断路径——建议新规则先以 opt-in/env 开关或 advisory 上线一轮，再收紧（对齐 ARS 的默认 OFF + opt-in 风格）。
- **benchmark 漂移**：新增类后需要同步技术文档（189/199/202 等）与 benchmark 用例计数（当前 10 类 49 例）。
- **双分支同步**：所有后端改动需 cherry-pick release/win7 并跑 py38 兼容检查。
- **范围控制**：P0 四项都落在已有模块内（不新增子系统/表），表中新增字段注意 v5x 迁移约定。

---

## 7. 参考文件索引（外部项目）

- ARS：`academic-research-skills/docs/ARCHITECTURE.md`、`academic-pipeline/references/ai_research_failure_modes.md`、`claim_verification_protocol.md`、`claim_audit_calibration_protocol.md`、`shared/references/claim_strength_ladder.md`、`academic-paper-reviewer/references/calibration_mode_protocol.md`、`sr-screener/SKILL.md`、`scripts/claim_audit_finalizer.py`、`scripts/check_revision_token_conservation.py`、`docs/design/2026-05-12-ars-v3.7.3-claim-faithfulness-and-contaminated-source-spec.md`
- PaperOrchestra：`methods/agents/content_refinement_agent.py`、`autoraters/agent_review.py`、`autoraters/prompts/lit_review_quality_prompts.py`、`autoraters/sxs_paper_quality.py`、`autoraters/citation_f1.py`、`utils/prompt_utils.py`、`utils/scholar_utils.py`
- ResearchStudio：`ResearchStudio-Idea/skills/scoop_check/SKILL.md`、`idea_spark/references/quality-flow.md`、`ideate_generate.txt`、`bottleneck_identify.txt`、`ideation-patterns/overview.md`、`ResearchStudio-Reel/skills/paper2assets/SKILL.md`、`paper2poster/references/staged_fill.md`
- STORM：`knowledge_storm/storm_wiki/modules/{persona_generator,knowledge_curation,outline_generation}.py`、`collaborative_storm/engine.py`
- nature-skills：`skills/nature-polishing/manifest.yaml`、`references/style-guardrails.md`、`skills/nature-figure/scripts/{validate_figure,audit_pdf_text,audit_panel_alignment,audit_figure_collisions}.py`、`skills/nature-shared/core/consistency-sweep.md`
- patent-disclosure-skill：`prompts/iteration_context.md`、`merger.md`、`tools/iteration_dialog_log.py`

---

## 8. 本次实施计划：M1（P0 批次）详细设计

> 分支：`feat/research-pipeline-academic-opt`（worktree `.worktrees/feat-research-pipeline-academic-opt`）
> 范围：仅 P0 四项（P0-4 → P0-3 → P0-2 → P0-1）。P1/P2 留在本文档 §3，后续批次再做。
> 约束：`research_pipeline/router.py` 已 791/800 行（架构棘轮），新增端点一律走子路由模块。

### M1-1 完整性门升级（P0-4）

改动文件：
- `backend/research_pipeline/integrity_modes.py`：
  - `ModeVerdict` 增 `INSUFFICIENT_EVIDENCE`（LLM 缺少判定所需材料时返回）；`_VERDICT_PROTOCOL` 与 M1/M3/M5/M6 prompt 更新判定说明。
  - `OverrideAction`（`fix` / `override_with_reason` / `accept_insufficient`）+ `ModeOverride`（mode/action/reason/decided_at，理由非空校验）。
  - 阻塞规则（对标 ARS 2.5/4.5）：FAIL 永远阻塞且不可被 override 清除；SUSPECTED 阻塞（pre 阶段 M4 仅 flag；post 阶段零容忍全阻塞）；INSUFFICIENT_EVIDENCE 对 M1/M3/M5/M6 阻塞（需用户补日志），对 M2/M4/M7 仅提示；post 阶段（`strict=True`，`stage == "post_integrity"` 自动启用）SUSPECTED/INSUFFICIENT 全阻塞。
  - `pending_items`（阻塞且未被 override 清除的项）；`passed` = 无 FAIL ∧ 引用接地无未知 key ∧ 无 pending（**语义收紧**：SUSPECTED 不再静默通过，需逐条 `override_with_reason` 留档或重跑修复）。
  - `apply_override(report, mode, action, reason)` 纯函数返回新报告；`report_id` 随机 uuid；`to_dict`/`audit_summary()` 含 strict/overrides/pending/insufficient 统计。
  - `run_all_modes(..., strict=None)`：strict 默认由 stage 推导。
- `backend/research_pipeline/integrity_router.py`（新子路由，避开 800 行棘轮）：
  - `POST /{project_id}/integrity-check/override`：`{report_id, mode, action, reason}` → 查内存报告存储 → `apply_override` → 返回更新后的响应。
- `backend/research_pipeline/router.py`：检查端点接入报告存储（`report_id` 返回）/ 覆盖子路由挂载 / 响应 DTO 补 `report_id`、`strict`、`pending_count`、`insufficient_count`、`overrides`；`ModeVerdictDTO.verdict` 统一大写（修复前端 `VERDICT_LABEL` 大小写失配的潜在地雷）。
- `backend/research_pipeline/process_record.py`：新增「失败模式审计日志（Failure Mode Audit Log）」小节——从 `integrity_report` 产物 metadata 聚合（PRE/POST 各最新一份：verdict 列表 + overrides + 待裁定项）。
- 前端：`types.ts` 增 `INSUFFICIENT_EVIDENCE` 与新字段；`IntegrityReport.tsx` 增标签/待裁定展示/override 操作；`IntegrityCheckPanel.tsx` 接入 `overrideIntegrityCheck`；`researchPipelineApi.ts` 增 API。
- 测试：`test_integrity_modes.py` 更新 + 新增（4 值解析、阻塞规则、override 清除、post 零容忍、非法 override 拒绝）；新 `test_integrity_override_router.py`；`test_process_record.py` 补审计日志用例；`IntegrityCheckPanel.test.tsx` 更新。
- benchmark：`integrity_verdict` 类增 insufficient_evidence 样例；新增 `integrity_gate` 评估（blocking/pending/override 后的 passed 语义）。

### M1-2 修订防漂移（P0-3）

- 新 `backend/revision_coach/drift.py`：
  - 强度梯子（英文+中文短语分级：consistent-with/may-suggest < associated-with/relates-to < predicts < contributes-to < affects/influences/leads-to < causes/determines/demonstrates/proves；中文近义并入）。
  - `detect_claim_strength_drift(old_draft, new_draft)`：句子对齐（difflib）→ 比较强度级别/hedge/caveat → `DriftFinding(kind ∈ strengthened|weakened|hedge_lost|hedge_added|caveat_removed)`。
  - `check_token_conservation(old_draft, new_draft)`：数字 token（含百分比）+ `[cite:key]` 的多重集增删清单。
  - `assess_revision_drift(old, new, dispositions=())`：汇总 findings + token 守恒 + 处置状态（`restore` 记录 / `authorize_with_reason` 需理由 / `pause` 留待处理）→ `status ∈ clean|pending|disposed`。
- `backend/revision_coach/rr_matrix.py`：`build_rr_matrix(..., previous_draft="", drift_dispositions=())` 增 `drift` 字段。
- `backend/revision_coach/router.py`：`rr-matrix` 请求/响应补字段；新增 `POST /drift-check` 独立端点。
- 前端：`types.ts`/`RrMatrixPanel.tsx` 展示 drift 摘要与 findings。
- 测试：新 `test_revision_drift.py`；`test_rr_matrix.py` 补；benchmark 新类 `revision_drift`。

### M1-3 Claim 级引用审计（P0-2）

- `backend/research_pipeline/fact_check.py`：
  - `parse_fact_verdict` 增 `defect_stage`（source_description/metadata/citation_anchor/synthesis_overclaim/negative_constraint_violation/not_applicable）与 `retrieval_method`（not_attempted/not_found/failed/evidence_found）字段（默认值保持向后兼容）。
  - `classify_claim_audit(item)` 确定性分级 → `severity ∈ high|medium|low|ok` 与 `warn_kind ∈ claim_not_supported|negative_constraint_violation|fabricated_reference|partial_support|unverified`。
  - `scan_uncited_assertions(draft)`：实证动词（英文 showed/demonstrated/proved/confirmed/observed/found + 中文 表明/显示/证明/证实/发现）+ 无 `[cite:...]` → advisory 列表。
  - `select_claims_for_audit(draft, max_claims)`：分层采样——高影响 claim（含数字/因果词/引用标记）全取 + 其余按等距桶哨兵取样（min 3 / 不超过上限）。
  - `run_fact_check` 结果增 `audit`（`high_warn_count`、`blocks_export`、`findings`、`uncited_assertions`）；`blocks_export` = 存在 high 级 finding（供 FINALIZE 门禁消费，先行 advisory 暴露）。
- `backend/research_pipeline/standalone_fact_check.py`：DTO 透传新字段（可选默认）。
- 测试：`test_fact_check.py` 更新 + 新增（defect/retrieval 解析、分级、未引断言、分层采样、blocks_export）；benchmark 新类 `claim_audit`。

### M1-4 选题新颖性核验（P0-1）

- 新 `backend/research_ideation/novelty_check.py`：
  - `NoveltyQueryTerms` / `CollisionCandidate` / `NoveltyFinding` / `NoveltyReport`（status `checked|unverified`、level 5–1、overlap 0–4、axes、delta）。
  - 确定性：`parse_query_terms`（LLM 严格 JSON：四轴拆解 + signature_terms 3–5 + alias_terms 2–4）、`score_overlap(terms, candidate)`（词面命中 0–4）、`compute_level(max_overlap)=5-max_overlap`、`filter_by_windows`（signature 10 月 / alias 48 月双通道，无日期保留）、`build_delta`。
  - `run_novelty_check(brief, *, llm_call=None, search_fn=None, now=None)`：无 LLM 时用 key_concepts 确定性生成检索词；无 search_fn / 无结果 → `status="unverified"`（显式降级，不阻塞）。
- `backend/research_ideation/router.py`：新增 `POST /novelty-check`（`{session_id}` → 读 brief 计算报告；LLM 用 agent 的 llm_client；检索走 literature 侧可注入 search_fn）。
- 测试：新 `backend/tests/unit/test_research_ideation_novelty.py`（或对应目录）覆盖纯函数与 run_novelty_check 降级路径；benchmark 新类 `novelty_check`。

### 验收

- [x] `python -m backend.research_pipeline.benchmark` 全绿（14 类 79 例全部通过，win7）
- [x] 新增/受影响 pytest 全绿（535 passed；sage-backend-py38 环境）
- [x] `node scripts/architecture-check.mjs` 通过（文件行数棘轮；benchmark 评估器拆至 `benchmark_ext.py`）
- [x] 前端 `tsc --noEmit` / vitest 相关用例通过 / eslint 通过
- [x] 技术文档同步（§190 §十三 / §194 §七 / §197 §八 / §198 §七 / §199 §七 + README）

---

## 9. M2（P1 批次）实施设计

> 分支：`feat/research-pipeline-academic-m2`（worktree `.worktrees/feat-research-pipeline-academic-m2`，基于 main `64a83914a`，M1 已合入）
> 约束：`research_writing/router.py` 770/800 行、`benchmark.py` 692/800 行——新评估器一律进 `benchmark_ext.py`；writing router 只做最小接线。
> 沿用 M1 约定：纯函数 + benchmark 新/扩用例 + 前端可选、py38 原生 typing（win7 同步时 PEP 604 守卫会拒 `X | Y` 注解）。

### M2-1 审稿升级（P1-1）
- `peer_review/models.py`：`Finding` 增 `grounding`（"" 未声明 / "paper" / "external" / "none"）。
- `peer_review/reviewers.py`：OUTPUT_SPEC 增可选第 6 栏「依据」（论文|外部规范:出处|无）；`parse_findings` 解析；`bind_findings` 为缺省项推导（evidence_ok→paper，否则 none）。
- `peer_review/synthesizer.py`：`effective_severity` 对 `grounding == "none"` 或未绑定证据统一降一级（单次降级，不叠加）。
- `peer_review/calibration.py`：`run_calibration(..., replicates=1, bootstrap_samples=0, bootstrap_seed=7)`——逐例多次审稿多数投票（平票取更严）、replicate 一致率；`bootstrap_decision_profile_intervals`（确定性 seed、百分位 CI）；`calibration_status`（not_calibrated / directional / profile_measured：n≥5 双侧 replicates≥3）。
- `peer_review/router.py`：CalibrationRequest 增 `replicates`（1–5）与 `bootstrap_samples`（0–2000），响应 metrics 增 `replicates/calibration_status/replicate_agreement_rate/fnr_ci/fpr_ci/balanced_accuracy_ci`。

### M2-2 引用存在性门补强（P1-3）
- `literature/verify.py`：新增 `ArxivLookup`（export.arxiv.org Atom 解析，fail-soft）；`title_similarity`（difflib 归一标题）+ DOI 标题相似度门（<0.70 → `doi_mismatch`）；`PaperMetadataVerdict` 增 `lookup_verified` 三值（true / false 仅 ID-keyed 全 mismatch / unresolvable）；`TTLMetadataCache`（JSON 文件、90 天 TTL、30 天 stale 提示）与 `lookup_with_cache` 组合器（测试注入 fake lookup）。
- benchmark 新类 `citation_verification`（compare / similarity / verdict 分类）。

### M2-3 写作规则库扩充（P1-5）
- `research_writing/quality_check.py`：新增 `overclaim`（proves/conclusively/unprecedented/superior/revolutionary/无可辩驳/前所未有…）、AI-slop 词表扩充（compelling/meticulous/seamless/navigate/landscape/illuminate/unveil/transformative/innovative）、`em_dash`（"—" 超过 3 次提示）、`consistency`（同值不同精度写法、连字符/空格变体如 state-of-the-art vs state of the art）。全部 advisory。
- benchmark `writing_quality` 扩例。

### M2-4 PRISMA 双人盲筛 QC（P1-2）
- 新 `literature/dual_screen.py`：`merge_dual_decisions`（一致→定案；分歧/缺一侧→unclear 待裁定，无静默默认；flow 计数）；`agreement_metrics`（po / Cohen's kappa / PABAK，极端 prevalence 并报，pe=1 时 kappa=None）；`select_qc_sample`（排除条目可复现抽样，默认 min 20）；`near_miss_items`（排除但命中纳入关键词的边界条目）；`build_dual_report`（合并 + 信度 + QC 样本 + near-miss + amendment log 透传）。
- `literature/router.py`：`POST /{run_id}/prisma/dual`（`decisions_a` 可省略→按 criteria 确定性生成；`decisions_b` 由调用方/第二筛提供；落盘 `prisma_dual_screen.json`）。
- benchmark 新类 `prisma_dual`。

### M2-5 选题门禁 IdeaSpark 化（P1-4）
- `research_ideation/models.py`：`MethodLineageNode(name, age_years, provenance)`、`UserDirectionDisposition(verdict, reason)`；`RQBrief` 增 `bottleneck_statement/method_lineage/user_direction/excluded_direction/user_direction_disposition`（全默认值，旧会话兼容）。
- `quality_gate.py`：`check_bottleneck`（缺→missing_bottleneck；`[cite:key]` <2→bottleneck_needs_citations；含"我们提出"类解法措辞→bottleneck_mentions_solution）、`check_user_direction`（verbatim span 接地 + disposition 必填 + departed 需理由）、`check_method_lineage`（age_years >16 → old_method_lineage 提示）；并入 `QualityReport`（advisory）。
- `agent.py` finalize prompt/解析 + `router.py` DTO 透传；前端 types 补可选字段。
- lean pattern 库：`backend/skills/skill_md/shipped/research-ideation/references/ideation-patterns.md`（15 条 Definition/Operational signature/When to apply + anti-patterns 仅审计用）。
- benchmark 新类 `ideation_contract`。

### M2-6 导出统一（P1-6）
- `research_writing/references.py`：`SUPPORTED_STYLES` 增 `gbt7714`（顺序编码制 [n]、[J]/[EB/OL] 文献类型标识）。
- 新 `research_writing/latex_export.py`：`render_latex_bundle(draft, papers, style)` 纯函数——Markdown 子集→LaTeX（标题/段落/**bold**/*italic*/[cite:key]→\cite{bibkey}，key 安全化）+ references.bib 生成 + unknown_keys（bib 内嵌 filecontents 保证单文件可用）。
- `research_writing/router.py` export 端点支持 `format="latex"`（最小接线 ≤10 行）。
- benchmark 新类 `citation_format`（gbt7714 / latex 产物断言）。

### M2 验收
- [x] benchmark 全绿（18 类 95 例：新增 citation_verification 6 / prisma_dual 4 / ideation_contract 4 / citation_format 2）
- [x] 受影响 pytest 全绿（sage-backend 931 passed；win7 同步时再跑 sage-backend-py38 + py38 守卫）
- [x] ruff / architecture-check / 前端 tsc+vitest / 技术文档同步（§191 §193 §195 §198 §199 §202 + README）

---

## 10. M3（P2 批次）实施设计

> 分支：`feat/research-pipeline-academic-m3`（worktree `.worktrees/feat-research-pipeline-academic-m3`，基于 main `725c7bacd`，M1/M2 已合入）
> 约束：`research_pipeline/router.py` 753/800、`research_writing/router.py` 787/800、`benchmark.py` 715/800——新逻辑一律进新模块 / 子路由。
> 沿用 M1/M2 约定：纯函数 + benchmark 新类 + py38 原生 typing（win7 同步时 PEP 604 守卫会拒 `X | Y` 注解）。
> 边界：**P2-7 专利线不做**（不在科研流水线范围，保持 YAGNI）。

### M3-1 文献内核并发锁 + 失效传播（P2-1 ①⑤）
- 新 `backend/literature/run_lock.py`：`acquire_run_lock(run_dir, *, pid, now, stale_after, token)` 上下文管理器——`run.lock`（JSON：pid/owner/token/acquired_at/heartbeat_at/heartbeat_epoch）；`os.open(O_CREAT|O_EXCL)` 原子建锁；锁存在且心跳未超过 `stale_after`（默认 300s，env `SAGE_LITERATURE_LOCK_STALE_SECONDS`）→ `RunLockBusy`；过期 → 接管（记 takeovers）；`heartbeat()` 刷新；释放仅当 token 相符（不删别人的锁）。`lock_status(run_dir, now)` 只读查询。
- 挂点：`transactions.prepare` / `transactions.record` / `commands.run_stage` 均包在锁内；`RunLockBusy` → `PipelineError("run_locked")`（router 映射 409）。`GET /{run_id}` payload 增 `lock`。
- 新 `backend/literature/pipeline/invalidation.py`：`detect_stale_stages(run_dir)`——对每个已记录 receipt 的阶段，比对 receipt/request 记录的输入 sha 与当前文件 sha（`stale_inputs` / `modified_output` / `missing_file`）；navigator 对 stale 阶段不跳过并附 `Finding("stale_inputs")`（失效传播：上游重跑 → 下游自动变回未满足）；`GET /{run_id}` 增 `stale_stages`。
- benchmark 新类 `literature_kernel`（锁取得/忙拒/过期接管/错 token 释放幂等 + stale 检测/传播）。

### M3-2 LLM 步骤自动执行（P2-1 ②）
- 新 `backend/literature/pipeline/auto_runner.py`：`build_stage_messages(run_dir, stage, request, max_input_chars=8000)`（prompt.md + 输入文件（截断）+ request_id 协议）；`parse_stage_result(raw, request_id)`（围栏容忍；缺 request_id 补填；不一致 → error）；`async run_auto(run_dir, llm_call, max_steps=4)`——next_step 驱动：LLM 步 → prepare → llm_call → parse → record；COMMAND 步 → run_stage；USER_STEP/TERMINAL/失败 → 停；返回 {steps, stopped_reason, next}。
- `literature/router.py`：`create_literature_router(llm_provider=None)`；`POST /{run_id}/auto`（max_steps 1–8，默认 1；无 LLM → 503）。
- 前端：RunsPanel llm_step 分支加「自动执行」按钮（`literatureApi.autoRun` + IPC `literature_run_auto` + manifest 再生）。
- benchmark：`literature_auto`（fake llm：合法结果→ok；坏 JSON→parse_error；request_id 不一致→contract_rejected；command 步自动跑）。

### M3-3 来源/事实池统一协议 + 双项目桥接 + 规划大纲 hint（P2-1 ③④）
- 新 `backend/research_pipeline/source_pool.py`：`PoolPaper`/`PoolFact`；adapter `pool_from_literature_papers` / `pool_from_passport_corpus` / `pool_from_orch_facts`；`merge_pools`（DOI / 归一标题+年去重，记 duplicate origins）；`pool_stats`。
- 新 `backend/research_pipeline/stage_bridge.py`：`PHASE_TO_STAGES`（6 阶段 → 9 阶段多对一）、`pipeline_stage_to_phase`、`project_phase_for_completed`（由已完成阶段集合推当前 ResearchPhase）、`bridge_report(project_phase, pipeline_stage)`。
- 新 `backend/research_pipeline/outline_hint.py`：`outline_hint_from_planning_items(items)`（level ≤2 → sections；id `s01…`；无项 → None），`research_pipeline_tool._do_outline` 在 passport 无 outline_hint 时回退规划大纲。
- benchmark 新类 `source_pool`。

### M3-4 评测体系升级（P2-2）
- 新 `backend/research_pipeline/measurement.py`：held-out 测量信封——`build_envelope(experiment_id, rubric_text, judge_results, adjudicated=None)`（rubric_sha256、judge_families 去重、replicates、agreement 重算、raw 与裁定并列）、`not_run_envelope(experiment_id, reason)`（NOT_RUN 一等公民）、`validate_envelope`（家族 ≥2 / replicate ≥2 / sha256 形状 / agreement 一致）。
- 新 `backend/research_writing/citation_metrics.py`：`citation_f1(cited_keys, gold_keys, p0_keys=())`（precision/recall/f1 + missing_p0 + p0_recall）+ `citation_f1_from_text`；接入 `agentic_eval` writing 用例结果（新增 `citation_f1` 字段，不改 `ok` 语义）。
- 新 `backend/research_pipeline/sxs_eval.py`：`run_sxs_pair(left, right, judge_call, rubric)` 正反两序成对评测（`parse_sxs_verdict`、`aggregate_sxs` 位置偏置不一致 → tie + position_bias）。
- 文档：`docs/technical/244-research-capability-matrix.md`（机制 → 证据等级 → 可声明上限）+ README 行。
- benchmark 新类 `measurement`（envelope 合法性 / NOT_RUN）+ `citation_metrics` + `sxs_eval`。

### M3-5 STORM 视角提问（P2-3）
- 新 `backend/literature/perspective.py`：`parse_personas(raw, max_personas=3)`（宽容解析）、`build_persona_prompt(topic)`、`compress_dialogue_history(turns, recent=4, max_words=2500)`（近 4 轮全文、旧轮只留问题——STORM 压缩）、`unused_evidence_questions(used_urls, results, limit=3)`（未被引用的相关结果打分出题）、`build_persona_queries(topic, personas, llm_call)`。
- `wiki/deep_research.py`：`generate_search_queries(..., perspectives=False, persona_llm_call=None)` 可选视角增强（默认关闭，不改变现有行为）。
- benchmark 新类 `perspective_queries`。

### M3-6 图表 trace + 演示实测 QA（P2-4）
- 新 `backend/research_pipeline/figure_trace.py`：`FigureTraceEntry`（artifact_id/source_data/transformation{script,hash}|pointer/caption_claim/supported_claims/limitations——6 必填 key）、`parse_figure_table_trace(raw)`、`validate_trace_entries(entries)`（缺 key→FAIL；vague transformation→untraceable）、`cross_check_manuscript(entries, draft)`（双向：列出 claim 必须引用该 artifact；稿件对该 artifact 的使用必须列出；limitation 可见性；block vs advisory 分级）。
- 新 `backend/research_writing/presentation_qa.py`：`classify_fill_ratio`（OVERFLOW>1.10 / SPILLAGE 1.00–1.10 / FULL 0.90–1.00 / SPARSE 0.70–0.90 / EMPTY<0.70）+ `inspect_pptx_bytes(data)`（python-pptx 读文本框几何 + 字号估算行数 → fullRatio 分档 + 溢出/稀疏汇总）——`enhancements_router` presentation 响应增 `qa`。
- benchmark 新类 `figure_trace` 与 `presentation_qa`。

### M3-7 文稿多版本留痕（P2-5）
- 迁移 v53 `writing_draft_versions`（session_id/version/draft/char_count/created_at，幂等）+ `research_writing/store.py`：`update_session` 草稿变更时自动快照（按 session 递增 version）；`list_draft_versions` / `get_draft_version` / `restore_draft_version`（恢复 = 快照当前 + 回写旧稿）。
- 新子路由 `research_writing/draft_router.py`：`GET /sessions/{id}/draft-versions`、`GET /sessions/{id}/draft-versions/{version}`、`POST /sessions/{id}/draft-versions/{version}/restore`（挂在主 router，避开 787/800 棘轮）。
- 测试：store round-trip + 恢复 + 迁移幂等。

### M3-8 Skill 分层瘦身（P2-6）
- 参照 research-ideation 先例，把长 shipped skill 的可选大块移入 `references/`：`paper-writing`、`cnki-research`、`academic-search`（SKILL.md 保留核心路由 + 按需引用指针）。
- 测试：shipped skills 装载 / 资源索引断言。

### M3 验收
- [x] benchmark 全绿（27 类 140 例：新增 9 类 45 例 —— literature_kernel 7 / literature_auto 5 / source_pool 5 / measurement 5 / citation_metrics 4 / sxs_eval 4 / perspective_queries 4 / figure_trace 6 / presentation_qa 5；评估器拆到 `benchmark_ext_m3.py`，`benchmark_ext.py` 保留 M2 评估器 + `EXT_EXPECTED_KEYS`）
- [x] 受影响 pytest 全绿（research_pipeline+research_writing+tools 756 + literature/skills/deep_research/migrations 429 + literature 全套 652；review 修复后 994 复跑通过；ruff 通过；architecture-check 通过——main.py / test_schema_migrations.py 基线随棘轮协议 +8/+41；前端 tsc + vitest 22 + prettier 通过；py38 守卫 0 违规 + hazard 扫描 0）
- [x] 技术文档同步（182 §九/§十一、191 端点表、199 §九、202 §七、新 244 能力矩阵 + README 行）
- [x] review 修复（4 HIGH：run.lock 写入窗口/接管守卫串行化/inode 释放/自动心跳线程；失效检测 request_superseded 防 prepare 洗白；assembled/gates/export receipt 记真实输入；2 MEDIUM：auto_runner 降级不中止 + run_locked stopped_reason + 线程池卸载；3 LOW：source_pool DOI 去重登记标题、figure_trace 归一化 artifact 匹配、benchmark `_case_int`）
