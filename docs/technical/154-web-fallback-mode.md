# Web Fallback Mode（网页回退模式）

> Win7 用户在 Electron 21 无法升级时，可通过浏览器访问 Sage 核心功能。

---

## 1. 设计目标

| 项         | 值                                                                              |
| ---------- | ------------------------------------------------------------------------------- |
| 触发场景   | Win7 SP1 用户 Electron 21 CVE 无法修复时的降级通道                              |
| 技术栈     | 后端 FastAPI + 前端 Vite build（`dist-web/`）                                   |
| 认证方式   | `SAGE_LOCAL_AUTH_TOKEN`（与桌面端相同）；Web 支持 URL param `?token=xxx`        |
| 浏览器要求 | Chrome 109+ / Edge 109+ / Firefox ESR 102+（Win7 最后支持的版本）             |
| 浏览器选择 | 启动器自动探测 + 版本校验；**不再回落 OS 默认浏览器**（Win7 的默认是 IE）      |
| 范围       | Phase 1 MVP：聊天/会话核心功能；桌面端专属功能（文件选择器、Office 导入等）降级 |

## 2. 架构概览

```
┌─────────────────────────────────────────────────────────────┐
│                        Browser                               │
│  http://127.0.0.1:8765/?token=<random-token>                │
│  token → localStorage['sage_auth_token']（index.html 引导）    │
└────────────────────┬────────────────────────────────────────┘
                     │ 同源 HTTP：Authorization: Bearer <token>
                     ▼
┌─────────────────────────────────────────────────────────────┐
│                   FastAPI Backend                             │
│                                                              │
│  ┌──────────────────┐    ┌───────────────────────────────┐  │
│  │  StaticFiles     │    │  /api/v1/* (REST endpoints)   │  │
│  │  mount "/"       │    │  require_local_auth           │  │
│  │  dist-web/       │    │  (Bearer or ?token=)          │  │
│  └──────────────────┘    └───────────────────────────────┘  │
│                                                              │
│  LocalAuthMiddleware:                                        │
│    - 非 /api/ 路径（dist-web 产物 + SPA 路由）→ public        │
│    - /api/*、/health/ready、/docs 等 → require token          │
└─────────────────────────────────────────────────────────────┘

前端传输层（无 window.electronAPI 时自动启用，见 §4）：
  invoke(cmd)        → COMMAND_ROUTES（electron/commands.ts）→ 同源 fetch
  backendRequest()   → 同源 fetch（json/text/arraybuffer/timeout）
  listen(chat-stream-*) → GET /api/v1/chat/stream/{id} NDJSON 直读
```

## 3. 后端实现

### 3.1 配置（Task 1）

`backend/config/__init__.py`:

```python
def is_web_mode() -> bool:
    return os.getenv("SAGE_WEB_MODE") == "1"
```

### 3.2 静态文件服务（Task 2）

`backend/main.py` 模块级挂载：

```python
_WEB_DIST_PATH = Path(
    os.environ.get("SAGE_WEB_DIST_PATH", str(Path(__file__).parent.parent / "dist-web"))
)

if is_web_mode():
    if _WEB_DIST_PATH.exists():
        from fastapi.staticfiles import StaticFiles
        app.mount("/", StaticFiles(directory=str(_WEB_DIST_PATH), html=True), name="web")
```

- 环境变量 `SAGE_WEB_DIST_PATH` 可覆盖默认路径（用于测试）
- `html=True` 启用 SPA fallback（未知路径返回 index.html）

> 2026-11-26：Windows 上 Python `mimetypes` 初始化会读取注册表中按扩展名
> 登记的 Content Type。内网机器常见 `.js` 被历史软件登记为 `text/plain`，
> Starlette 会据此把入口 chunk 以 `Content-Type: text/plain` 下发，浏览器
> 按规范拒绝执行 `<script type="module">`，表现为 8 秒后显示"当前浏览器
> 无法加载 Sage"（浏览器控制台报"使用了不允许的 MIME 类型"）。现在挂载前
> 调用 `register_web_static_mime_types()`（`backend/api/web_static.py`）
> 强制 `.js/.mjs/.css` 的标准 MIME，覆盖注册表值。

### 3.3 认证扩展（Task 3）

`backend/api/local_auth.py` 扩展：

```python
# Web mode: accept ?token=<value> as Bearer-equivalent
if is_web_mode():
    url_token = request.query_params.get("token")
    if url_token and hmac.compare_digest(url_token, expected):
        return True
```

公开路径扩展：

```python
if is_web_mode():
    if path == "/" or path.startswith("/assets/") or path == "/favicon.ico":
        return True
```

### 3.4 公开路径（Web Mode）

| 路径                                                                               | 认证要求                                       |
| ---------------------------------------------------------------------------------- | ---------------------------------------------- |
| `/health`、`/health/proof`                                                         | 无                                             |
| 所有非 `/api/` 路径（`/`、`/assets/*`、`/sage.svg`、`/pet.html`、字体、SPA 路由…） | 无（Web mode 下，dist-web 产物本身无用户数据） |
| `/health/ready`                                                                    | 需要 token（body 含逐模块错误详情）            |
| `/docs`、`/redoc`、`/openapi.json`                                                 | 需要 token                                     |
| `/api/v1/*`                                                                        | 需要 token                                     |

> 2026-11-24：此前白名单只有 `/`、`/assets/*`、`/favicon.ico`，导致页面根目录静态资源
> （如 `/sage.svg` Logo/favicon）在网页模式返回 401。现改为"非 `/api/` 全部公开 +
> 敏感非 API 路径显式保护"。

## 4. 前端实现

### 4.1 浏览器传输层（2026-11-24 补齐）

早期版本只提供了 `platform.ts` 适配层，但主应用的 API 调用实际走
`desktopInvoke` / `desktopEvent` / `backendRequest` 三条 Electron IPC 通道，
浏览器里全部 fail-closed —— 页面能渲染，但会话/聊天/设置全部报"后端服务不可用"。

现在三条通道在 `window.electronAPI` 缺失时自动回退到同源 HTTP
（`src/shared/api/webTransport.ts`）：

| 通道                  | 浏览器实现                                                                                                           |
| --------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `invoke(cmd, args)`   | 查 `COMMAND_ROUTES`（`electron/commands.ts`，纯模块，与主进程同一份路由表）→ fetch；请求体 camelCase→snake_case      |
| `backendRequest(req)` | 直接 fetch 指定 path，支持 json/text/arraybuffer 与 timeout                                                          |
| `listen(event)`       | `chat-stream-{id}` → `GET /api/v1/chat/stream/{id}`、`shell-stream-{id}` → NDJSON 逐行回调；主进程专属事件静默 no-op |

不在路由表中的通道是 Electron 专属功能（PTY、窗口管理、浏览器面板等），
浏览器调用会得到"The X 仅在 Sage 桌面端可用"的可读错误，UI 按已有降级逻辑提示。

### 4.2 Token 引导（index.html，ES5 内联脚本）

`backend.cli.web` 打开 `http://127.0.0.1:<port>/?token=…`。首页在模块 bundle
之前用一段纯 ES5 内联脚本：

1. 读取 `?token=` 并写入 `localStorage['sage_auth_token']`；
2. 通过 `history.replaceState` 从地址栏移除 token（保留其余 query 与 hash 路由）；
3. 存储失败也不阻断页面加载。

这样所有后续请求（`webTransport.ts`、`webAccessClient`、附件上传等直连 fetch）
都能带上本地凭据，与 Electron 主进程注入的能力凭据同口径。具体用哪个 header
取决于请求路径 —— 见 4.3。

### 4.3 请求头分工：`Authorization` vs `X-Sage-Local-Authorization`

浏览器传输层必须区分两种身份，**不能都塞进 `Authorization`**：

| Header                       | 承载内容                 | 出现场景                     |
| ---------------------------- | ------------------------ | ---------------------------- |
| `Authorization`              | 上游服务商 API Key       | LLM 代理（`/api/v1/llm/**`） |
| `X-Sage-Local-Authorization` | 本地能力凭据（后端鉴权） | 所有需要本地鉴权的请求       |

**为什么**：LLM 代理请求本身就要带 `Authorization: Bearer <上游 API Key>`。
若把本地能力也写进 `Authorization`，两者必然互相覆盖 —— 上游 key 被本地 token
顶掉时后端会 401（"本地授权凭据无效或缺失"），上游 key 被顶掉时上游会 401
（"API Key 无效"）。后者正是网页模式下配置端点时的报错来源：用户填的 key 是对的，
却收到"上游返回 401：API Key 无效或已过期"。

**实现**（`src/shared/api/webTransport.ts`）：

- `getWebCapabilityHeaders()` 返回 `X-Sage-Local-Authorization: Bearer <token>`；
- `backendRequestViaHttp()` 用 `Headers` 对象合并调用方 header（大小写不敏感，
  避免 `authorization` / `Authorization` 产生两份、最终发送哪份不确定），
  再叠加调用方自带的 header —— 调用方的 `Authorization` 优先，不被覆盖；
- 与 Electron 主进程中继（`electron/main.ts` `sage:backend-request`）语义一致。

**后端侧**（`backend/api/local_auth.py` / `backend/api/llm_proxy_routes.py`）：

- `is_local_auth_valid()` 在 `/api/v1/llm/`（及旧 `/api/v1/llm-proxy/`）路径上
  以 `x-sage-local-authorization` 为准，不去读上游 key；
- `_filter_request_headers()` 在转发给上游前丢弃 `x-llm-provider-url` 与
  `x-sage-local-authorization`（内部头），本地能力**不会泄漏给第三方服务商**；
- 仅当 `authorization` 等于本地能力本身时才丢弃，否则原样透传给上游。

### 4.4 平台适配层（platform.ts）

`ElectronPlatform` / `WebPlatform` 保留用于 `usePlatform()`（`DesktopOnlyTooltip`
等桌面端专属功能提示）。`WebPlatform` 也会读 URL token 并落 localStorage，
但主链路不依赖它 —— 上面的 4.2 是权威引导。

### 4.5 老浏览器兜底（诊断面板）

Win7 自带 IE 不支持 `<script type="module">`，此前表现为永久白屏。首页在 8 秒内
检测 `#root` 仍为空时，渲染一段**纯 ES5** 的诊断面板：

| 面板区块   | 内容                                                                                                |
| ---------- | --------------------------------------------------------------------------------------------------- |
| 缺失能力   | 逐项列出当前浏览器缺少的能力（ES Modules / fetch / AbortController / ResizeObserver）                |
| 可用浏览器 | 后端探测到的本机浏览器；兼容者渲染成可点击按钮，不兼容者标注"版本过低，不建议使用"                |
| 手动地址   | 只读的 `http://127.0.0.1:<port>/?token=…` + 「复制地址」按钮                                      |
| 状态提示   | 检测中 / 成功 / 失败（401 凭据失效有单独文案）                                                      |

实现要点：

- **ES5 + `XMLHttpRequest`**：IE 11 没有 `fetch`，面板用 XHR 调后端；
- **渲染到 `document.body` 下的 `position:fixed` 覆盖层**（id `sage-compat-panel`），
  **不**覆写 `#root.innerHTML`；另起 `watchForSpa()` 每秒轮询，`#root` 一旦挂载
  即移除覆盖层，避免与迟到的 React 挂载互相踩踏；
- **认证复用引导脚本留下的 `localStorage['sage_auth_token']`**，
  以 `Authorization: Bearer <token>` 发出（与 SPA 一致）；
- **能力探测名称与后端 `server.requires` 对齐**：面板先本地探测一次，
  拿到后端响应后再按 `server.requires` 复算；
- ⚠ **CSP 哈希陷阱**：`vite.config.ts` 的 `cspInjectionPlugin()` 用正则
  `/<script(?![^>]*\bsrc=)[^>]*>([\s\S]*?)<\/script>/g` 扫描内联脚本算 sha256。
  注释里若出现字面量 `<script ...>`，正则会把它当成真标签，**算出的摘要属于
  错误的字节**，生产 CSP 反而会拦截真正的脚本。兜底脚本的注释措辞已规避，
  并由 `test_no_script_tag_named_inside_html_comments` 锁住。

### 4.6 诊断与一键换浏览器端点

兜底面板依赖两个后端端点（`backend/api/web_compat_routes.py`，在
`backend/main.py` 以 `prefix="/api/v1"` 挂载）。

#### `GET /api/v1/web/compat`

```json
{
  "server": {
    "build_target": "es2020",
    "requires": ["ES Modules", "fetch", "AbortController", "ResizeObserver"]
  },
  "detected": [
    {
      "id": "chrome",
      "name": "Google Chrome",
      "version": "120.0.6099.109",
      "compatible": true
    },
    {
      "id": "firefox",
      "name": "Mozilla Firefox",
      "version": null,
      "compatible": false
    }
  ]
}
```

`version` 为 `null` 表示 `--version` 输出无法解析（此时 `compatible` 必为 `false`）。

#### `POST /api/v1/web/open-browser`

请求体 `{"browser_id": "chrome"}`；响应：

```json
{ "ok": true, "browser_id": "chrome", "name": "Google Chrome", "compatible": true }
```

| 状态码 | 含义                                             |
| ------ | ------------------------------------------------ |
| 200    | 已用该浏览器打开 Sage                            |
| 400    | `browser_id` 为空                                 |
| 403    | 非 loopback 来源                                  |
| 404    | 后端未探测到该 `browser_id`（含"传入路径"的情况） |
| 409    | 该浏览器版本过低（低于兼容门槛），拒绝拉起      |
| 500    | 进程拉起失败                                      |

#### 安全约束

- **仅 loopback**：`request.client.host ∈ {127.0.0.1, ::1}`，否则 403；
- **探测白名单**：`browser_id` 必须命中 `detect_installed_browsers()` 的返回值，
  调用方**不能**传入任意可执行路径 —— 该端点无法被用来拉起任意进程；
- **同源 URL**：目标地址由后端用**自己持有的**端口与能力凭据拼出
  （`build_web_url(port, token)`），调用方无法影响跳转目标；
- **响应体不含 token**：`LocalAuthMiddleware` 的约定是能力凭据绝不由 API 回传。

## 5. 启动方式

安装版与源码目录共用 `backend/cli/web.py` 的启动逻辑：

1. 选定端口：从 `8765` 起最多尝试 10 个端口，跳过被占用者；
2. 生成（或复用）`SAGE_LOCAL_AUTH_TOKEN`；
3. 等待 `/health` 就绪（默认 30 秒，使用 urllib 轮询，Win7 无 curl 亦可）；
4. 按 §5.1 的优先级选出**兼容**浏览器，用应用模式打开
   `http://127.0.0.1:<port>/?token=<token>`（**不使用 OS 默认浏览器**）；
5. 前台运行 `uvicorn`，`Ctrl+C` 停止。

### 5.1 浏览器选择机制

启动器**不再使用 OS 默认浏览器**（Win7 的默认是 IE，无法运行 bundle）。

#### 探测与版本校验

`detect_installed_browsers()` 按平台扫描已安装的 Chrome / Edge / Firefox，
并逐个读取版本：

| 平台   | 探测位置                                                                       |
| ------ | ------------------------------------------------------------------------------ |
| Windows | `%LOCALAPPDATA%` / `%ProgramFiles%` / `%ProgramFiles(x86)%` 下的固定相对路径   |
| macOS  | `/Applications/<浏览器>.app/Contents/MacOS/<可执行文件>`                        |
| Linux  | `shutil.which()` 查 `google-chrome(-stable)` / `chromium(-browser)` / `microsoft-edge(-stable)` / `firefox` |

**版本读取策略**：

| 场景                  | 方法                                                                     |
| --------------------- | ------------------------------------------------------------------------ |
| Windows + Chrome/Edge | 扫描 exe 同级目录下的 `X.Y.Z.W/` 版本目录（避免 `--version` 启动 GUI） |
| Windows + Firefox     | 执行 `firefox.exe --version`（Firefox 在 Windows 上正常输出到 stdout）   |
| Linux/macOS           | 执行 `exe --version`（所有浏览器在 POSIX 上正常工作）                    |

> 2026-12-01：此前 Windows 上的 Chrome/Edge 也走 `--version` 子进程，但在 Windows 上
> Chrome/Edge 的 `--version` 会启动一个 GUI 窗口而不是写 stdout，导致版本探测失败。
> 现改为扫描版本目录（与 `backend/tools/browser_cdp.py:chromium_major_version` 同策略）。

兼容门槛：Chrome/Edge ≥ 109、Firefox ≥ 102。版本解析失败按**不兼容**处理
（`version=None`）。

#### 优先级解析（`resolve_browser_preference()`）

后者覆盖前者：

| 优先级 | 来源                                     | 说明                       |
| ------ | ---------------------------------------- | -------------------------- |
| 1      | `--browser <id\|path>` 命令行参数        | 最高，浏览器 id 或绝对路径 |
| 2      | `SAGE_WEB_BROWSER` 环境变量               | 同上                       |
| 3      | `${SAGE_USER_DATA_DIR}/web-browser.json` | 上次成功使用的浏览器 id    |
| 4      | 自动探测（Chrome → Edge → Firefox）        | 兜底                       |

偏好文件格式：

```json
{ "browser_id": "chrome", "last_used": "2026-12-01T09:41:12.345678+00:00" }
```

- `browser_id`：`chrome` / `edge` / `firefox` 之一；
- `last_used`：UTC 的 ISO 8601 时间戳；
- 目录不可写或 `SAGE_USER_DATA_DIR` 未设置时静默跳过，不影响启动
  （安装版的 `SageWeb.cmd` 默认把它设为 `%APPDATA%\Sage`）。

#### 应用模式启动

`_launch_browser_app_mode()`：

| 浏览器      | 启动参数                            |
| ----------- | ----------------------------------- |
| Chrome/Edge | `--app=<url>`（独立窗口，无地址栏） |
| Firefox     | `-new-window <url>`                 |

#### 兜底行为

| 情况               | 行为                                                                            |
| ------------------ | ------------------------------------------------------------------------------- |
| 有兼容候选         | 启动第一个；**未显式指定**时把偏好写回 `web-browser.json`                       |
| 有候选但全都不兼容 | 打印每个候选的版本与"不兼容（需 x.y+）"，**不打开任何浏览器**，并提示手动访问 URL |
| 一个候选都没有     | 打印安装建议与 URL                                                              |

服务在任何情况下都继续运行（URL 仍然有效，可手动粘贴到其它浏览器），
**不会**回落到 `webbrowser.open()` —— 那正是 Win7 打开 IE 白屏的根因。

### 5.2 安装版（Windows）

安装包在 `resources/dist-web` 内置前端产物，并提供开始菜单入口：

- **开始菜单 → Sage 网页模式**（`SageWeb.cmd`，快捷方式由 `build/installer.nsh` 创建）
- 或直接双击安装目录下的 `SageWeb.cmd`

`SageWeb.cmd` 使用内置 Python（`resources/python/python.exe`）运行
`python -m backend.cli.web`，无需系统 Python / Node / curl。若 `8765` 被占用，
会自动顺延到下一个空闲端口，浏览器地址随之变化。

### 5.3 源码目录（scripts/sage-web.bat）

```batch
scripts\sage-web.bat
```

要求已激活后端环境（`conda activate sage-backend-py38`）。若 `dist-web/index.html`
不存在会先执行 `npm run build:web`，随后调用 `python -m backend.cli.web`。

### 5.4 Linux/macOS（手动）

```bash
npm run build:web
SAGE_WEB_MODE=1 python -m backend.cli.web
```

### 5.5 打包结构

| 来源                    | 打包位置                        | 机制                                    |
| ----------------------- | ------------------------------- | --------------------------------------- |
| `dist-web/`             | `resources/dist-web`            | `electron-builder.yml` `extraResources` |
| `resources/SageWeb.cmd` | 安装根目录 `SageWeb.cmd`        | `electron-builder.yml` `extraFiles`     |
| 开始菜单快捷方式        | `$SMPROGRAMS\Sage 网页模式.lnk` | `build/installer.nsh` `customInstall`   |

`release.yml` / `release-win7.yml` 在 electron-builder 打包前执行
`npm run build:web`，`ci.yml` 亦执行以提前拦截构建失败，确保安装包不会缺失
`resources/dist-web`。

## 6. 功能降级

| 功能类别    | 桌面端 | Web 模式 | 说明                 |
| ----------- | ------ | -------- | -------------------- |
| 聊天/会话   | ✅     | ✅       | 核心功能，完整可用   |
| Wiki        | ✅     | ✅       | 通过 API 访问        |
| 文件选择器  | ✅     | ❌       | 需要 Electron IPC    |
| Office 导入 | ✅     | ❌       | 需要本地文件系统访问 |
| 桌面控制    | ✅     | ❌       | 窗口管理、托盘等     |
| MCP 服务器  | ✅     | ⚠️       | 部分功能可用         |

`DesktopOnlyTooltip` 组件在 Web 模式下显示提示并禁用按钮。

## 7. 测试

### 7.1 单元测试

| 测试文件                                                  | 覆盖范围                                                                                  |
| --------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| `backend/tests/test_web_config.py`                        | `is_web_mode()` 配置                                                                      |
| `backend/tests/test_web_serve.py`                         | 静态文件挂载                                                                              |
| `backend/tests/test_web_auth.py`                          | Token 认证扩展 + Web 静态路径公开规则                                                     |
| `backend/tests/test_cli_web.py`                           | 启动器（选端口 / token / 等待就绪 / URL 编码 / 缺失产物退出码）+ 浏览器探测与版本校验         |
| `backend/tests/test_web_compat_routes.py`                 | 兼容端点（loopback 守卫 / 探测结果序列化 / 启动白名单 / 同源 URL / 凭据不回传）           |
| `src/shared/api/__tests__/webTransport.test.ts`           | 浏览器传输层：路由映射 / snake_case / 204 / 错误状态码 / NDJSON 中继                      |
| `src/shared/api/__tests__/backendRequest.test.ts`         | Web 回退走同源 fetch；本地能力放 `X-Sage-Local-Authorization`、不占用 `Authorization`     |
| `src/features/manage-endpoints/__tests__/api.test.ts`     | 端点连通测试：上游 401 与本地 401 的错误文案区分（4.3）                                   |

### 7.2 集成测试

`backend/tests/test_web_integration.py` 覆盖完整流程：

- 有效 token 通过 URL param 加载应用
- 有效 token 通过 Bearer header 加载应用
- 无 token 返回 401
- 无效 token 返回 401
- 静态资源无需认证
- 健康端点公开
- HTML 不依赖 electronAPI
- JS 使用 optional chaining

同文件内的 `TestWebCompatFallbackPage` 覆盖兜底面板与端点的联动：

- 兜底页静态形状：必须用 `XMLHttpRequest`（IE 无 `fetch`）、必须引用
  两个兼容端点、必须读 `localStorage['sage_auth_token']`、必须渲染
  一键换浏览器按钮与复制地址、必须保留 `<script type="module">` 入口；
- 兜底页 CSP 陷阱回归：HTML 注释里不得出现字面量 `<script ...>`，
  否则 `vite.config.ts` 的 `cspInjectionPlugin()` 会算出错误摘要；
- 端点行为：未认证 401、`/open-browser` 启动被探测到的浏览器且响应
  不含 token、拒绝非探测到的 `browser_id`、拒绝非 loopback 来源。

运行测试：

```bash
pytest backend/tests/test_web_integration.py -v
```

## 8. 环境变量

| 变量                    | 说明                                      | 默认值                       |
| ----------------------- | ----------------------------------------- | ---------------------------- |
| `SAGE_WEB_MODE`         | 启用 Web 模式（设为 `1`）                 | 未设置                       |
| `SAGE_WEB_DIST_PATH`    | 前端构建产物路径                          | `./dist-web`                 |
| `SAGE_LOCAL_AUTH_TOKEN` | 认证 token（必填）                        | 自动生成                     |
| `PYTHON_BACKEND_PORT`   | 后端起始端口                              | `8765`                       |
| `BACKEND_URL`           | 启动器写入的实际后端地址                  | `http://127.0.0.1:8765`      |
| `SAGE_WEB_BROWSER`      | 强制使用指定浏览器（`chrome` / `edge` / `firefox` 或绝对路径） | 未设置                       |
| `SAGE_USER_DATA_DIR`    | 用户数据目录；设置后浏览器偏好写入该目录下的 `web-browser.json` | 安装版由 `SageWeb.cmd` 设为 `%APPDATA%\Sage` |

> 端口被占用时，启动器在 `PYTHON_BACKEND_PORT` 起的 10 个端口内顺延，并把实际端口
> 写回 `PYTHON_BACKEND_PORT` / `BACKEND_URL`。

## 9. 安全考虑

1. **Token 传输**：URL param 会出现在浏览器历史和服务器日志中；建议本地使用（`127.0.0.1`）
2. **CSP**：Web 模式不注入 CSP（`dist-web` 构建跳过 Electron 的 CSP meta 注入）；Electron 产物仍按 index.html 内联脚本自动计算 `sha256-*`。后续如需收紧可在 FastAPI 加安全响应头
3. **同源直连**：浏览器传输层只允许同源请求，token 仅存于该源的 localStorage；能力凭据与 Electron 主进程相同，均由 `backend.cli.web` 每次启动随机生成
4. **HTTPS**：生产部署应使用反向代理（nginx/caddy）启用 HTTPS
5. **兼容端点的 loopback 守卫**：`/api/v1/web/compat` 与 `/api/v1/web/open-browser`
   额外检查 `request.client.host ∈ {127.0.0.1, ::1}`，非 loopback 一律 403。
   该检查叠在 `LocalAuthMiddleware` 之上（后者要求 Bearer 凭据），形成双重防线
6. **浏览器白名单**：`/open-browser` 只能拉起**本进程探测到的**浏览器，调用方
   不得传入任意可执行路径 —— 该端点无法被滥用启动任意进程
7. **同源跳转**：`/open-browser` 的目标 URL 由后端用**自己持有的端口与凭据**拼出，
   调用方无法影响浏览器跳转目标；响应体也不含 token（`LocalAuthMiddleware` 约定）
8. **兜底面板**：面板用 `Authorization: Bearer <localStorage['sage_auth_token']>`
   认证，401 时显示"授权凭据已失效，请重新启动 Sage 网页模式"，引导用户重启

## 10. 与桌面端的关系

| 维度     | 桌面端                    | Web 模式            |
| -------- | ------------------------- | ------------------- |
| 启动方式 | Electron                  | 浏览器              |
| 认证     | Bearer header（IPC 注入） | URL param 或 Bearer |
| 文件系统 | 完整访问                  | 无（纯 API）        |
| 更新     | Electron 自动更新         | 刷新浏览器          |
| 平台支持 | Win7+ / macOS / Linux     | 任何现代浏览器      |

Web 模式是桌面端的**降级通道**，而非替代品。桌面端功能完整，Web 模式保留核心功能。

## 11. 未来扩展

- Phase 2：包装更多原生组件（PetSettings 等 115 个功能）
- Phase 3：PWA 支持（离线缓存、安装到桌面）
- 远程部署：Docker 镜像 + HTTPS 反向代理
