---
title: 记忆系统
description: 三层记忆、观察层、实体图与本地存储。
---

# 记忆系统

Sage 的核心价值是"记忆优先"：跨会话记住你的偏好、项目上下文与历史决策。
**所有记忆本地存储，可查看、可编辑、可删除。**

## 结构

| 层 | 记什么 |
| --- | --- |
| 工作记忆 | 当前项目、当前任务上下文 |
| 情景记忆 | 发生过的事：会议、决策、待办（带 `occurred_at` 事件时间） |
| 语义记忆 | 提炼出的事实与知识 |
| 用户画像 | 身份、偏好、习惯（常驻问题答案页） |
| **观察层** | 证据化的观察（带证据链、proof_count、演进史） |
| **实体图** | 人名/项目/会议等实体与关系（`memory_links` 含因果/时间边） |

## 排序与检索

- v2 **乘性排序**：相关性主导，recency / importance / confidence / proof 做 ±10–20% 微调
  （公式：`final = relevance_rank × Π(1 + w·(x − 0.5))`）
- 检索走本地向量（sqlite-vec）+ BM25 混合
- 离线评测基线（golden set）保证排序改动有量尺

## 本地 embedding

- 默认可用 Hash embedding（256 维）；启用 **ONNX `bge-small-zh-v1.5`**（512 维，本地推理）
  后语义召回显著更好——首次启动有引导下载
- 模型与向量全部在本机，数据不出本机

## 治理

- 设置 → 记忆：开关、保留期、策略
- 观察层有独立浏览界面（`/memory/observations`）；记忆可做去重合并、归档/恢复、质量治理（分位预算清理最差条目）
- 归档的记忆保留只读视图，不占热检索

## 常见问题

**记忆不工作？** 检查 `EMBEDDING_MODEL` 配置与本地向量检索（`sqlite-vec`）是否就绪
（`pip show sqlite-vec`）；可在设置 → 诊断中运行 Sage Doctor。

**占空间太多？** 设置 → 记忆策略调整保留期或手动触发修剪；进化系统会定期摘要归档。

延伸：[本地 AI 模型](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/50-local-ai-models.md) ·
技术专题 [§243 记忆系统优化](https://github.com/oneMuggle/sage/blob/main/docs/technical/243-memory-hindsight-optimization.md)
