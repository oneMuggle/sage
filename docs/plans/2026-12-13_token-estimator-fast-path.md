# Token 估算热路径提速（CJK 计数正则化）

> 2026-12-13 · 分支 `feat/context-mgmt-p2i-token-estimator-fast` · 双分支交付（main + release/win7）

## 背景与目标

`token_estimator.estimate_tokens` 是全系统唯一估算入口，每个请求都会对
**消息列表 + 工具 schema + 上下文明细**多次调用。其 CJK 计数实现为纯 Python
逐字符循环（每字符对 8 个码点区间做 `any()`）：

```python
cjk = sum(1 for c in text if _is_cjk_char(c))
```

实测（本机，sage-backend 环境，102 工具 schema 序列化 76,527 字符）：

| 实现 | 耗时 |
|---|---|
| 现行逐字符 | **74.4 ms** / 次 |
| 正则计数（等价改写） | **2.7 ms** / 次 |

单次请求中 tools 估算至少发生 2 次（`legacy_routes._tools_tokens` +
`context_breakdown` 的 `tools` 桶），另有消息历史/摘要输入等按文本大小的
估算——纯估算开销合计可达 100–300 ms/请求，且随工具/历史增长线性放大。

目标：把 CJK 计数改为 C 引擎正则计数，**结果逐值不变**（金标准测试守门），
不改任何调用口径/估算公式。

## 涉及文件与模块

| 文件 | 变更 |
|---|---|
| `backend/chat/token_estimator.py` | 用模块级编译正则 `_CJK_CHAR_RE`（同一 `_CJK_RANGES` 程序化构建）实现 CJK 计数；`_calibrated_heuristic` 改用它；`_is_cjk_char` 保留 API 但基于正则 fullmatch |
| `backend/tests/unit/chat/test_token_estimator_cjk.py` | 新增区间边界/补充平面/混合文本等价测试 |

## 技术方案

1. **正则构建与区间单一事实源**：`_CJK_CHAR_RE = re.compile("[" + "".join(
   re.escape(chr(a)) + "-" + re.escape(chr(b)) for a, b in _CJK_RANGES) + "]")`
   —— 直接从既有 `_CJK_RANGES` 生成，后续增删区间自动同步，不会出现两套口径。
   补充平面（0x20000–0x2FA1F）在 Python 正则 char class 中可正常表示。
2. `_calibrated_heuristic`：`cjk = len(_CJK_CHAR_RE.findall(text))`；其余公式
   （0.7 tok/CJK 字、3.5 字符/tok、`max(1, int(...))`）逐字不变。
3. `_is_cjk_char(char)` 保留（内部/潜在外部使用者）：改为
   `_CJK_CHAR_RE.fullmatch(char) is not None`（空串返回 False）。
4. **不做**额外的结果缓存/序列化优化（正则化后 tools 估算 ~4ms，已足够；
   缓存引入失效面，KISS）。

## 实施步骤

- [x] 步骤 1：新增边界/补充平面/混合文本等价测试（锁定行为）
- [x] 步骤 2：正则化 `_calibrated_heuristic` / `_is_cjk_char`（76KB：74.4ms→7.6ms）
- [x] 步骤 3：估算相关全量套件 102 passed（含 BMP 65,536 码点 0 不一致验证）
- [x] 步骤 4：复测基准 + ruff / py38 / 架构门禁全绿
- [ ] 步骤 5：技术归档 §8.21；PR（main）→ cherry-pick win7 → 双合并
- [ ] 步骤 6：删除本计划（双分支 docs PR）；记忆更新

## 风险与后续

- **行为漂移**：CJK 计数必须逐值一致（含区间端点与补充平面）；由边界测试
  与既有金标准测试双保险。正则在极端病态输入（超长单行）下仍线性。
- 其他潜在热路径（工具 schema 序列化 1.4ms/次、`estimate_messages_tokens`
  逐消息循环）本批不优化，正则化后收益已覆盖主要开销。
