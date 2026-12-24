---
title: 知识库与 Wiki
description: 本地 Wiki、RAG 服务、剪藏扩展与 @ 引用。
---

# 知识库与 Wiki

## 本地 Wiki

在 Sage 里维护个人知识库：

- 创建 / 编辑条目，版本管理
- 对 Wiki 内容直接做 LLM 问答
- 数据存在本地数据库，可控可删

## RAG 服务

仓库自带独立的 `services/rag-service`：对本地文档建索引、做检索增强；
与对话里的 `@` 引用和 RAG 工具对接。

## 浏览器剪藏扩展

`extension/wiki-clipper` 浏览器扩展：把网页剪藏进本地 Wiki（标题/正文/链接结构），
供后续检索与问答。

## @ 引用

在输入框用 `@` 把以下内容带进对话：

- 工作区内的**文件**、**文档**（docx/xlsx/pptx/pdf/tex）
- 知识库条目、表格数据
- 文件引用输入支持拖拽与 @ 菜单，会话内回显

## 项目上下文

在侧边栏项目区可以为每个项目沉淀：

- **项目说明**（description）
- **项目指令**（instructions，进入对话上下文）
- **资料**（资料管理：添加/删除/保存当前回答为资料）

会话显式归属项目并支持移入移出；项目级规则与 `~/.sage/SAGE.md` 全局规则共同生效。

延伸：用户手册 [Wiki 知识库](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/03-wiki.md) ·
[项目上下文](https://github.com/oneMuggle/sage/blob/main/docs/user-manual/16-project-context.md)
