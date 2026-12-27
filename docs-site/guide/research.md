---
title: 科研流水线
description: 从选题到定稿的九阶段论文工作台。
---

# 科研流水线

科研工作区（`/research`）把 **构思 → 文献 → 规划 → 写作 → 自检 → 审稿 → 修订 → 终检 → 定稿**
九个阶段串成一条流水线。每个阶段有明确确认点：确认（可备注）后才进入下一阶段；
已完成阶段可回看、可重做；状态保存在后端，关掉窗口再回来能接着做。

## 九个阶段

| # | 阶段 | 标识（`&stage=`） | 要点 |
| --- | --- | --- | --- |
| 1 | 构思 | `ideation` | 选题契约（瓶颈/方向接合）、新颖性核验（Scoop Check） |
| 2 | 文献调研 | `literature` | 检索/skill、PRISMA 系统综述双筛（一致性 κ/PABAK）、书目核验 |
| 3 | 研究规划 | `planning` | 规划大纲（持久化）、方法与数据计划 |
| 4 | 论文写作 | `writing` | 分节写作、写作规则库（overclaim/一致性）、引用存在性门 |
| 5 | 完整性自检 | `pre_integrity` | **强制阶段**：完整性门（四值判定 + 修订防漂移） |
| 6 | 模拟审稿 | `review` | **强制阶段**：审稿 grounding、评审校准（gold set） |
| 7 | 修订教练 | `revision` | 强度梯子、token 守恒、处置留档 |
| 8 | 终检 | `post_integrity` | **强制阶段**：claim 级引用审计、fact-check |
| 9 | 定稿导出 | `finalize` | 引文样式、Word/Markdown/打印稿、汇报/海报 PPT、双语摘要、AI 使用声明 |

强制阶段（完整性自检、模拟审稿、终检）**不能跳过**；其余阶段可填理由跳过。

## 入口

- 侧边栏「科研工作区」（`/research`）
- 项目行菜单「打开科研工作台」（科研类型项目）
- 深链：`/research?project=<项目 ID>&stage=<阶段>` 直接进入指定阶段

首次使用会弹出「选择起始阶段」：默认从构思开始；已有稿件可选更靠后的阶段起步（并"导入已有稿件"）。

## 单环节工具

不想走整条流水线时，可单独运行一次：审稿、完整性检查、引用检查、大纲生成、事实核查、
双语摘要、审稿校准。

## 关键机制（口径说明）

基于 `docs/technical/244-research-capability-matrix.md` 的「可声明上限」：

- 确定性门禁（完整性门、引用存在性门、修订防漂移、Scoop Check）按提交规则执行并可复核
- 引用存在性门做 arXiv / DOI / 标题相似度核验；索引覆盖不全时输出"未核实"而不是放行
- 审稿校准输出重复一致率与 bootstrap CI
- **这些门禁不是"论文质量提升"的承诺**——它们拦截可确定检出的缺陷

## 产物与延续

- **产物链**：左侧记录每阶段登记的产物
- **流水线护照**：导出快照，在另一台机器断点续接
- **过程记录**：修订/审稿轨迹 + 可选 AI 自省摘要

延伸：用户手册 [科研流水线](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/67-research-pipeline.md) ·
能力矩阵 [§244](https://github.com/oneMuggle/sage/blob/main/docs/technical/244-research-capability-matrix.md)
