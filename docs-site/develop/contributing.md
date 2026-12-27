---
title: 贡献指南
description: 开发环境、测试与 CI、worktree 并行、双分支同步与提交规范。
---

# 贡献指南

## 先读设计哲学

贡献前请阅读 [PHILOSOPHY.md](https://github.com/oneMuggle/sage/blob/main/PHILOSOPHY.md) —
四个核心原则：**记忆优先 · 渐进式自演化 · 透明可控 · 简单胜于复杂**。每个 PR 都应符合它们。

## 按层贡献（先选层，再选文件）

- **L1 内容**：`SKILL.md` 技能 / prompt / harness 预设——多数贡献不需要改内核。
  提交前跑 `python -m backend.cli.skills lint <skill-root>` 与 harness 检查
- 只有现有契约确实装不下时才往下层走

详细分层与检查清单见 [CONTRIBUTING.md](https://github.com/oneMuggle/sage/blob/main/CONTRIBUTING.md)。

## 开发环境

- 后端 Python：conda 环境 `sage-backend`（不要用系统 Python 安装依赖）
- 前端 Node：≥ 18
- 启动：`python -m backend.main`（:8765）+ `npm run electron:dev`（自动注入匹配的本地授权 token）

## 测试与门禁

```bash
npm run typecheck
npm run lint
npm run test:run            # Vitest
bash scripts/pytest.sh      # 后端 pytest
npx playwright test         # E2E（stub / live）
```

CI 门禁含：Lint、前端/后端测试、Electron build（linux/windows）、smoke、**依赖审计**、
**架构棘轮**（行数等基线只升不降）与 count-lines。

## 并行开发：worktree

多分支并行（如同时对齐 release/win7）用 `scripts/worktree.sh new <branch>`：
每个 worktree 自动分配独立端口对（8766/1421 起），**不要**在 worktree 里装包到共享的
`sage-backend` 环境（需要临时依赖用 worktree 内 venv）。

详见 [技术专题 §47](https://github.com/oneMuggle/sage/blob/main/docs/technical/47-git-worktree-workflow.md)。

## 双分支同步

- 新功能在 `main` 完成后**cherry-pick 到 `release/win7`**（附必要的 py3.8/pydantic 1.x 适配）
- **禁止** `git merge release/win7` 到 main、**禁止**删除 win7 分支
- 依赖版本各自钉死：`requirements.txt`（main）vs `requirements-py38.txt`（win7）
- 门禁数值（baseline 等）两分支各自独立计算

## 提交与发布

- Conventional Commits（`feat:` / `fix:` / `docs:` / `refactor:` …）
- 改动走 feature 分支 + PR；PR 需 CI 全绿
- CHANGELOG 采用 Keep a Changelog；发布档位 alpha → beta → rc → stable（见
  [技术专题 §30](https://github.com/oneMuggle/sage/blob/main/docs/technical/30-release-tiers.md)）

## 文档贡献

- 文档站（本站）源码在 `docs-site/`：`cd docs-site && npm run docs:dev` 本地预览
- 仓库内深水区文档：`docs/technical/` 编号章节顺延、`docs/user-manual/` 面向用户、
  `docs/plans/` 仅保留进行中的计划
