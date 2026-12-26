# 科研流水线能力矩阵（Capability Matrix）

> 一页纸声明：每个机制「现在能声称什么、不能声称什么」。
> 对标 ARS held-out 测量契约的 **Maximum licensed claim**——把证据等级与
> 可对外声明的上限写死，防止把确定性门禁的通过率说成「论文质量提升」。
<<<<<<< HEAD
> 关联：§203 科研流水线评测基准（28 类 163 例）、§213 agentic 端到端评测、
=======
> 关联：§199 科研流水线评测基准（28 类 163 例）、§210 agentic 端到端评测、
>>>>>>> origin/main
> `backend/research_pipeline/measurement.py`（测量信封）。

## 证据等级（由弱到强）

| 等级 | 含义 | 本仓库载体 |
|---|---|---|
| E0 设计 | 只有契约/文档 | 无 |
| E1 确定性门禁 | 带标签样例全绿的纯函数门禁（不涉 LLM 随机性） | benchmark 28 类 163 例 + pytest |
| E2 端到端（fake） | 工具循环/管线全流程 fake 模式通过 | `agentic_eval --fake` |
| E3 测量信封（live） | ≥2 judge 家族 × ≥2 replicate、rubric 预注册(sha256)、agreement 重算 | `measurement.py` 信封（需配置 LLM 手动跑） |
| E4 外部复现 | 第三方独立复现 | 暂无 |

## 机制 × 证据等级 × 可声明上限

| 机制 | 证据 | 可声明上限（maximum licensed claim） | 不可声明 |
|---|---|---|---|
| 完整性门（M1）7 模式 + 4 值判定 + override 留档 | E1：integrity_verdict 4 + integrity_gate 6 | 门禁按提交规则确定性执行；FAIL 永不被 override 清除 | 门禁判定与人类审稿一致 |
| 修订防漂移（M1）强度梯子 / token 守恒 / 处置 | E1：revision_drift 7 | 确定性检出强度升降、数字/引用增删，并要求处置留档 | 修订质量提升 |
| Claim 级引用审计（M1）分级 / 未引断言 / 分层采样 | E1：claim_audit 6（LLM 判定行为未测） | 审计输出结构化 defect_stage，high 级确定性阻断导出 | claim 判定准确率 |
| Scoop Check 新颖性（M1） | E1：novelty_check 7（检索 fail-soft） | 碰撞检出的确定性打分与显式 unverified 降级 | 新颖性保证 |
| 审稿 grounding + 校准 full（M2） | E1：review_binding 4 + reviewer_calibration 4 | 无依据意见降级一次；校准输出 replicate 一致率与 bootstrap CI | 校准到真实审稿人分布 |
| PRISMA 双筛 QC（M2） | E1：prisma_dual 4 | 一致性/分歧定案规则 + po/kappa/PABAK 三报 + QC 抽样可复现 | 双筛提高筛选准确率 |
| 引用存在性门（M2） | E1：citation_verification 6 | 四索引查询下 DOI/标题相似度阈值判定与三值 lookup_verified | 引用全部真实（索引覆盖不全） |
| 选题契约（M2） | E1：ideation_contract 4 | 瓶颈/方向接地/disposition 的 advisory 告警 | 选题质量提升 |
| 写作规则库（M2） | E1：writing_quality 6 | overclaim / AI-slop / em_dash / 一致性确定性告警 | AI 味消除 |
| GB/T 7714 + LaTeX 导出（M2） | E1：citation_format 2 | 引用样式与可编译 tex/bib bundle 确定性生成 | 排版符合期刊要求 |
| 文献 run.lock + 失效传播（M3） | E1：literature_kernel 7 | 并发 record 被拒 / 过期接管（守卫串行化 + 自动心跳）；上游重跑下游自动回退（含 request_superseded 不被 prepare 洗白） | 多机分布式一致 |
| LLM 步骤自动执行（M3） | E1：literature_auto 5（fake LLM）+ 手动 live | next_step 驱动自动推进，且不绕过五契约 | 自动执行产物质量 |
| 池统一 + 阶段桥接 + 规划大纲 hint（M3） | E1：source_pool 5 | 跨来源去重与 6↔9 阶段映射/对齐确定性 | 池内容完整 |
| 测量信封 / citation F1 / SxS（M3） | E1：measurement 5 + citation_metrics 4 + sxs_eval 4 | 测量带 NOT_RUN 一等公民与 agreement 重算；F1 公式与位置偏置检测 | 任何 live 质量结论（须另跑 E3） |
| STORM 视角提问（M3） | E1：perspective_queries 4 | persona 解析 / 历史压缩 / 未用证据出题的确定性行为 | 检索召回提升 |
| 图表 trace + 演示实测 QA（M3） | E1：figure_trace 6 + presentation_qa 5 | 条目 6 必填 key 校验、正反双向核对；fullRatio 五档估算（近似） | 渲染级排版正确（估算非渲染） |
| 草稿多版本留痕（M3） | pytest（store + 端点） | 草稿变更自动快照、时间戳版本永不被覆盖、恢复留痕 | 人工编辑体验改进 |
| 专利线（M4）：路由 / 查新门禁 / 交底自检 / 对照表 / 修订记录 | E1：patent_line 23 | 子技能路由与须点名门控；两轮合并去重、无摘要封顶、D1 日期门、三态门禁（不过降级）；六章自检；空证据不得标强；append-only 修订记录 | 专利授权前景 / 法律意见（对照表固定免责） |
| agentic 写作/审稿端到端（M2 前） | E2：agentic_eval --fake | 工具循环 → 事件收口 → 确定性核验契约成立 | 真实模型生成质量 |

## live 测量怎么跑（E3）

- 确定性门禁：`python -m backend.research_pipeline.benchmark`（28 类 163 例）；
- 端到端：`python -m backend.research_pipeline.agentic_eval --fake`（CI）或去掉
  `--fake`（需配置 LLM）；
- 测量信封字段与校验：`backend/research_pipeline/measurement.py`
  （`build_envelope` / `not_run_envelope` / `validate_envelope`）；
- **规则**：任何对外声明「质量提升」必须附 E3 信封（≥2 judge 家族 × ≥2 replicate +
  rubric_sha256 + agreement 重算），否则只能声明到表中「可声明上限」一栏。
