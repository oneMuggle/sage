# 怎么变成你自己的版本 + 示例对话（按需）

> 当用户想定制/派生本 skill（改触发词、私有化模板、写 Python 版），
> 或想看一次完整调用示例时阅读；正常检索流程不需要本文件。

## 怎么变成你自己的版本

### 路径 A:直接编辑这个文件

`~/.sage/skills/academic-search/SKILL.md` 会**优先**覆盖随包分发的版本。
改 `triggers` / `when_to_use` / `步骤` 就行,不用碰代码。

### 路径 B:派生新 skill

把整个目录复制为 `~/.sage/skills/my-cnki-search/SKILL.md`,改 `name`、自己定 `triggers` 和 `when_to_use`,互不冲突。

### 路径 C:跑通一次后沉淀为草稿

让 `skill_save` 工具把"你跑通的那次工具调用序列"沉淀为新 SKILL.md 草稿,经人工 review 后即可装载。

### 路径 D:高级用户写 Python skill

继承 `backend.skills.builtin.academic_search.AcademicSearchSkill` 类,自定义 `triggers` / `execute()`,然后 `registry.register()`。
库代码仍在,只删了 builtin 自动注册。

## 示例对话

> **用户**: 帮我找 5 篇大语言模型综述
>
> **LLM**: (读到本 SKILL.md,看 `when_to_use` 命中,按步骤执行)
> 1. 解析 → query="大语言模型综述", limit=5
> 2. URL → `get_site_adapter("cnki").build_search_url("大语言模型综述", limit=5)`
> 3. web_fetch → 拿到结果页
> 4. ask_user_question → 用户选"按相关度"
> 5. 解析输出 → Markdown 列表(5 篇综述)
