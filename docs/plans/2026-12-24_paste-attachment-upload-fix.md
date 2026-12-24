# 粘贴大文本转附件上传转圈修复（multipart 序列化 + 事件循环阻塞）

日期：2026-12-24
分支：`fix/paste-attachment-upload-multipart`（base: main `45419de5b`）

## 背景与目标

**现象**：在输入框粘贴 270KB 文本后，附件胶囊一直转圈（`status='uploading'` 的 Loader2）。

**已定位的两个叠加根因**（2026-12-24 诊断，含日志与实测证据）：

1. **上传请求永远是坏的（确定性 422）**：`electron/mediaIpc.ts` 用 `formdata-node@6` 的
   规格 FormData 直接作 `node-fetch@2` 的 `body`。node-fetch v2 不认识规格 FormData
   （`Body()` 走 `Buffer.from(String(body))` → 发出去的是字面量 `"[object FormData]"`，
   Content-Type `text/plain`），FastAPI `file: UploadFile = File(...)` 校验失败 →
   422 `{"detail":[{"type":"missing","loc":["body","file"]}]}`。
   实测：手工 multipart → 200/38ms；`form-data` 包（UTF-8 文件名 `粘贴文本.txt`）→ 200/29ms。
   影响面：**所有文档附件**（选文件 / 拖拽 / 粘贴文本）的选中即上传 + 发送兜底上传都走该 IPC。

2. **"一直"转圈的来源：后端事件循环被 web 工具同步阻塞 ~6 分钟**：
   `WebSearchTool`（`backend/tools/web_tool.py:271`）、`WebFetchTool`（`:494`）、
   `HttpDownloadTool`（`backend/tools/download_tool.py:321`）均为同步 `execute()`
   且未设 `is_blocking = True` → `backend/core/legacy/agent.py:2008-2009` 在事件循环
   线程直接执行 → `http_factory.retrying_send` 同步 httpx 重试 + sleep 把整个 FastAPI
   事件循环冻住（实测 19:29:04 → 19:35:03，uvicorn 无 access log，UI 轮询全排队）。

3. **兜底缺失**：`mediaIpc.ts` 的 fetch 无超时 → 后端冻结时 spinner 无上限。

**目标**：
- 文档附件上传恢复可用（multipart 序列化正确，含 UTF-8 文件名）。
- 联网工具不再阻塞事件循环（三个工具类补 `is_blocking = True`）。
- 上传 IPC 加上限超时，失败时胶囊及时变红。
- 补上让该 bug 漏过 CI 的缺口：mediaIpc 测试不再全 mock 序列化层。

## 涉及的文件与模块

| 文件 | 改动 |
| --- | --- |
| `electron/mediaIpc.ts` | 手工拼 multipart Buffer（替代 formdata-node FormData）；fetch 加超时（可注入 timeoutMs） |
| `electron/__tests__/mediaIpc.test.ts` | 新增真实序列化回归测试（本地 HTTP server + 真实 node-fetch），原有 mock 用例保留 |
| `backend/tools/web_tool.py` | `WebSearchTool.is_blocking = True`、`WebFetchTool.is_blocking = True` |
| `backend/tools/download_tool.py` | `HttpDownloadTool.is_blocking = True` |
| `backend/tests/**`（web_tool / download_tool 相关单测） | 断言 `is_blocking is True` |
| `docs/technical/131-attachment-pipeline.md` | 记录修复（multipart 手工构造 + 超时 + is_blocking 约束） |

不改：`useFileUpload.ts`（粘贴转附件逻辑本身正确）、`package.json`（不引入新依赖，
仿 `electron/specialistIpc.ts:80-86` / `electron/skillsIpc.ts:173-181` 的既有手工 multipart 模式）。

## 技术方案

### 1. `electron/mediaIpc.ts` — 手工 multipart + 超时

```ts
function buildMultipartBody(buffer: ArrayBuffer, filename: string, contentType: string) {
  const boundary = `----sage${crypto.randomUUID().replace(/-/g, '')}`;
  const safeName = filename.replace(/[\r\n"]/g, '_'); // 防 multipart 头注入
  const head = Buffer.from(
    `--${boundary}\r\n` +
    `Content-Disposition: form-data; name="file"; filename="${safeName}"\r\n` +
    `Content-Type: ${contentType}\r\n\r\n`, 'utf8');
  const tail = Buffer.from(`\r\n--${boundary}--\r\n`, 'utf8');
  return {
    body: Buffer.concat([head, Buffer.from(new Uint8Array(buffer)), tail]),
    contentType: `multipart/form-data; boundary=${boundary}`,
  };
}
```

- headers 追加 `Content-Type: multipart/form-data; boundary=...`（原来靠 FormData 自动设，
  实际设成了 text/plain）。
- 文件名以 UTF-8 字节直写 header：上一步已实测 starlette 将 `粘贴文本.txt` 原样回读
  （`original_filename` 不糊）。
- 超时：`fetch(url, { timeout: timeoutMs, ... })`（node-fetch v2 原生支持，默认 60_000ms）；
  `registerMediaIpc` 增加可选第 4 参数 `timeoutMs`（缺省 60s，既有调用方不改）。
  超时错误文案 `Upload failed: request timeout after Nms`。

### 2. 后端工具 `is_blocking = True`

`agent.py:2004-2007`：`is_blocking=True` 的工具走 `py_compat.to_thread(tool.execute, ...)`
（保留 ContextVar），不再在事件循环线程直接执行。三个联网同步工具补类属性即可。

### 3. 回归测试

`electron/__tests__/mediaIpc.test.ts` 新增 describe 块「real multipart serialization」：
- 不起 mock，起 `http.createServer` 捕获原始请求；
- 断言 Content-Type 是 `multipart/form-data; boundary=...`；
- 断言 body 含 `name="file"`、`filename="粘贴文本.txt"`（UTF-8）、payload 字节一致、结尾 `--boundary--`；
- 超时用例：server 不回包，`timeoutMs=50` → rejects。
（node-fetch 在 vitest node 环境可直接用真实实现；文件顶部现有 `vi.mock('node-fetch')`
需调整为 `vi.mock` 只作用于原 describe，或用 `vi.importActual` 还原——实现时处理。）

后端单测：在既有 web_tool / download_tool 测试文件中补 `assert WebSearchTool.is_blocking is True`
等三点断言。

## 实施步骤

- [x] 步骤 1：`electron/mediaIpc.ts` 改手工 multipart + 超时；`npx vitest run electron/__tests__/mediaIpc.test.ts`
- [x] 步骤 2：`mediaIpc.test.ts` 补真实序列化回归测试 + 超时用例，全绿
- [x] 步骤 3：后端三个工具类补 `is_blocking = True` + 单测断言；跑相关 pytest
- [x] 步骤 4：`tsc` / eslint 变更文件通过；`npm run build`（或等价 typecheck）通过
- [x] 步骤 5：更新 `docs/technical/131-attachment-pipeline.md`；commit + push + 建 PR（main，PR #4000）
- [ ] 步骤 6：CI 绿后 cherry-pick 到 `release/win7`（新 worktree）并建 PR
- [ ] 步骤 7：两个 PR 合并后删除本计划文档（并入 §131 后的归档流程）

## 风险评估与依赖

- **风险 1：UTF-8 文件名 header 解析**——已用 form-data 包对拍实测 200 且
  `original_filename` 正确；手工 multipart 与之字节级同构（raw UTF-8）。若个别
  环境解析异常，回退方案是改引 `form-data` 包（node_modules 已有 4.0.6）。
- **风险 2：`is_blocking=True` 改变工具执行上下文**——`py_compat.to_thread` 保留
  ContextVar（`agent.py:2004-2007` 注释明确），与 bash/browser 等已用同机制。
- **风险 3：超时误伤**——大文件（≤25MB）本地上传 60s 裕量充足；超时仅影响
  后端僵死场景（此时快速失败正是期望行为）。
- **风险 4：棘轮/守卫**——mediaIpc.ts 不在前端行数棘轮范围；Python 侧只加类属性。
- 依赖：无新依赖；双分支同步时 `release/win7` 无 py38 语法兼容问题（纯类属性）。
