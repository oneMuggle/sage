---
title: SKILL.md 编写
description: AgentSkills 规范的技能描述文件：结构、frontmatter、脚本与 lint。
---

# SKILL.md 编写

`SKILL.md` 是 Sage 兼容 [AgentSkills 开放规范](https://agentskills.io) 的 Markdown 技能描述文件。
每个技能是一个独立目录（缺省在 `~/.sage/skills/` 下）：

```
~/.sage/skills/
├── code-review/
│   ├── SKILL.md           # 技能描述（必填）
│   └── scripts/
│       └── lint.py        # 可选：脚本
└── commit/
    ├── SKILL.md
    └── references/
        └── style.md       # 可选：引用文档
```

## 最小骨架

```markdown
---
name: my-skill
description: 一句话描述这个技能做什么
---

# 详细指令（Markdown 自由格式）
```

- `name`：技能标识（目录名一致）
- `description`：何时使用本技能的一句话描述（参与技能选择）

## 可选目录

| 目录 | 用途 |
| --- | --- |
| `scripts/` | 技能可调用的脚本 |
| `references/` | 按需读取的参考文档 |
| `assets/` | 模板/静态资源 |
| `templates/` | 输出模板 |

## 校验与生命周期

```bash
python -m backend.cli.skills lint <skill-root>    # 提交前静态校验
```

技能三态：**active / stale / archived**（久未使用自动 stale；可手动归档与取消归档，
归档保留目录、删除才移除）。详见 [技能与 MCP](../guide/skills)。

## 进阶

- 从内置 builtin 迁移到 SKILL.md 的路径与限制
- `gating` 条件与 `dispatch` 规则
- 可共享分发：技能目录即产物

延伸：用户手册
[SKILL.md 编写指南](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/04-skill-md-authoring.md) ·
[从 builtin 迁移](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/05-skill-md-migration.md) ·
技术专题 [§28 Spec Conformance](https://github.com/oneMuggle/sage/blob/main/docs/technical/28-skill-md-spec-conformance.md)
