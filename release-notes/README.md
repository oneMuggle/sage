# Release Notes

用户友好的版本更新说明。

## 文件命名

```
v{version}.md
```

示例：
<<<<<<< HEAD
- `v0.4.9-alpha.62-win7.md`
- `v0.5.0-beta.1-win7.md`
- `v0.5.0-win7.md`
=======
- `v0.4.9-alpha.61.md`
- `v0.5.0-beta.1.md`
- `v0.5.0.md`
>>>>>>> origin/main

## 写作指南

### 原则

1. **用户视角**：描述"你能做什么"，而非"我们改了什么代码"
2. **简洁明了**：每个条目 1-2 句话，避免技术术语
3. **分类清晰**：亮点 / 新功能 / 改进 / 修复
4. **视觉友好**：使用 emoji 增加可读性

### 避免

```markdown
# 不好的示例
feat(orchestration): plan_progress 统一事件协议 + PlanningTimeline 时间线 (#2027)
```

### 推荐

```markdown
# 好的示例
### 📝 规划过程实时可见
你现在可以看到 AI 编排任务的规划进度和时间线，不再需要等待黑盒处理。
```

## 模板

```markdown
# Sage v{version} — {一句话主题}

> 发布日期：{YYYY-MM-DD}

## ✨ 亮点

### {功能名称}
{1-2 句话描述用户价值}

## 🚀 新功能

| 功能 | 说明 |
|------|------|
| {功能名} | {一句话说明} |

## 🔧 改进

- {改进描述}

## 🐛 修复

- {修复描述}

---

<<<<<<< HEAD
**完整技术变更** → [GitHub CHANGELOG](https://github.com/oneMuggle/sage/blob/release/win7/CHANGELOG.md)
=======
**完整技术变更** → [GitHub CHANGELOG](https://github.com/oneMuggle/sage/blob/main/CHANGELOG.md)
>>>>>>> origin/main
```

## 发布流程

1. 从 CHANGELOG.md 提取技术变更
2. 按模板撰写用户友好的 release notes
3. 保存为 `release-notes/v{version}.md`
4. 提交 PR 时一并包含

## 参考

- [ChatGPT Release Notes](https://help.openai.com/en/articles/6825453-chatgpt-release-notes)
- [Claude Release Notes](https://docs.anthropic.com/en/docs/release-notes)
- [Notion Changelog](https://www.notion.com/changelog)
