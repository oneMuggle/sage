# Release Notes

用户友好的版本更新说明。

## 文件命名

```
v{version}.md
```

示例：
- `v0.4.9-alpha.61.md`
- `v0.5.0-beta.1.md`
- `v0.5.0.md`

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

**完整技术变更** → [GitHub CHANGELOG](https://github.com/oneMuggle/sage/blob/main/CHANGELOG.md)
```

## 发布流程

1. **推荐**：准备 CHANGELOG 发布段的同一个 PR 里一并写 `release-notes/v{version}.md`
   （可先跑 `node scripts/generate-release-notes.mjs {version}` 生成草稿再润色），
   这样 tag 提交自带本版说明。
2. tag push 后：
   - `release.yml` / `release-win7.yml` 若发现 tag 提交缺本版说明，会用
     `generate-release-notes.mjs` 即时生成草稿（随 extraResources 打进安装包）；
   - `generate-release-notes.yml` 随后自动开 review PR 供人工润色（草稿定位为 review 起点）。
3. GitHub Release 正文由 `scripts/build-release-body.mjs` 组合「tier 提示 + 本文件内容」
   （win7 变体保留 Downloads 表/前置/风险声明模板），发布 step 用 `body_path` 写入；
   GitHub 自动生成的 PR 列表追加在正文之后作为技术附录。
4. 已发布 release 需要补正/回写润色后的说明：

   ```bash
   node scripts/build-release-body.mjs --tag v{version} --repo oneMuggle/sage --out release-body.md
   gh release edit v{version} --repo oneMuggle/sage --notes-file release-body.md
   # win7：--tag v{version}-win7（自动推断 win7 变体）
   ```

## 参考

- [ChatGPT Release Notes](https://help.openai.com/en/articles/6825453-chatgpt-release-notes)
- [Claude Release Notes](https://docs.anthropic.com/en/docs/release-notes)
- [Notion Changelog](https://www.notion.com/changelog)
