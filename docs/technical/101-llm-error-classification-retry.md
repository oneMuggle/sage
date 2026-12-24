# LLM 错误分类与重试

> 实施于 PR #2574（release/win7）/ PR #2578（main）。

## 背景

Win7 LTS 用户反馈聊天时报错：

```
peer closed connection without sending complete message body (incomplete chunked read)
```

且**重试横幅不触发**，直接失败。

这条信息由 `httpcore` 在读取 chunked transfer 时上游过早关闭 TCP 连接抛出，
对应 `httpx.RemoteProtocolError`。它既不是 SSL 错误（TLS 握手已成功），
也不是 HTTP 状态码错误（响应头已收到），而是**流 body 传输中断**。

## 错误分类模型

`backend/core/legacy/llm_client.py` 的 `LLMClient._raise_classified_error()`
把底层异常统一映射为 `backend.core.errors.LLMError`（带 `LLMErrorType`）：

| 底层异常 | `LLMErrorType` | 可重试 |
| --- | --- | --- |
| `httpx.TimeoutException` | `TIMEOUT` | ✅ |
| `httpx.ConnectError` | `NETWORK` | ✅ |
| `httpx.RemoteProtocolError` / `ReadError` / `WriteError` | `NETWORK` | ✅ |
| `httpx.HTTPStatusError` 401 | `AUTH_FAILED` | ❌ |
| `httpx.HTTPStatusError` 429 | `RATE_LIMITED` | ✅ |
| `httpx.HTTPStatusError` 5xx | `SERVER_ERROR` | ✅ |
| `httpx.HTTPStatusError` 400/413 且响应体命中上下文溢出特征串 | `CONTEXT_OVERFLOW` | ❌ |
| `httpx.HTTPStatusError` 其余（含通用 400 / 403） | `UNKNOWN` | 状态码命中用户配置的 `llmRetryStatusCodes` 时可重试（2026-12-22） |
| `httpx.HTTPStatusError` 400 命中「模型不支持图片」特征串 | `UNKNOWN`（`non_retryable=True`） | ❌ |
| `httpx.HTTPStatusError` 403 命中 `blocked_provider_target`（代理安全拦截） | `UNKNOWN`（`non_retryable=True`） | ❌ |
| `ValueError` / `KeyError`（含 `json.JSONDecodeError`） | `PARSING` | ❌ |
| 其余异常 | `UNKNOWN` | ❌ |

可重试集合定义在 `backend/core/legacy/llm_client.py`：

```python
_RETRYABLE_ERROR_TYPES = frozenset(
    {
        LLMErrorType.RATE_LIMITED,
        LLMErrorType.SERVER_ERROR,
        LLMErrorType.TIMEOUT,
        LLMErrorType.NETWORK,
    }
)
```

`UNKNOWN` **不在**其中——这是本次修复的关键：分类落到 `UNKNOWN` 的失败，
无论底层是什么网络层异常，都会直接终止而不重试。

2026-12-22 起，重试判定统一走 `_is_retryable_error(llm_err, retry_status_codes)`：
内置集合之外，**分类为 `UNKNOWN`、状态码命中用户配置的 `llmRetryStatusCodes`、
且未被标记 `non_retryable`** 的错误也可重试。`CONTEXT_OVERFLOW`、`AUTH_FAILED`、
模型不支持图片与代理安全拦截因此天然被排除（即使勾选了对应状态码）。

## 根因：httpx 异常继承链与 `ConnectError` 不相交

httpx 0.26 的相关 MRO：

```
RemoteProtocolError → ProtocolError → TransportError → RequestError → HTTPError
ReadError           → TransportError → RequestError
WriteError          → TransportError → RequestError
```

三者都是 `TransportError` 子类，但**都不是 `ConnectError` 子类**。修复前的
`_raise_classified_error()` 只单列了 `httpx.ConnectError` 与
`httpx.TimeoutException`，于是 `RemoteProtocolError` 一路落到兜底分支：

```
UNKNOWN ∉ _RETRYABLE_ERROR_TYPES → 重试循环整体跳过 → 直接失败
```

同仓库 `backend/tools/http_factory.py` 的 `RETRYABLE_EXCEPTIONS`（工具层
HTTP 抓取重试）**早已**包含 `RemoteProtocolError` / `ReadError` / `WriteError`
——团队对这三类异常的"可重试"认知是一致的，唯独 `llm_client.py` 漏掉了。

## 修复

在 `_raise_classified_error()` 的 `ConnectError` 分支之后新增一条分支：

```python
# 流传输中断（chunked body 不完整 / 读写出错）→ 归为网络层失败，触发重试。
# 与 backend/tools/http_factory.py 的 RETRYABLE_EXCEPTIONS 口径一致。
if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)):  # noqa: UP038
    logger.error(f"LLM 流传输中断: {exc}")
    raise LLMError(LLMErrorType.NETWORK, f"LLM 连接中断: {exc}")
```

新分支既不会命中前面的 `TimeoutException`（超时是独立分支），也不会命中
`ConnectError`，位置放在其后以保持既有行为的优先级不变。

### 跨分支 lint 注意事项

`# noqa: UP038` **必须保留**：

- `main` 分支 `backend/ruff.toml` 的 `target-version = "py311"` 且选中了 `UP`，
  ruff 会报 `UP038 Use X | Y in isinstance call instead of (X, Y)`；
- 但 `X | Y` 形式只在 Python 3.10+ 运行时可求值，`release/win7`（Python 3.8）
  必须保留元组写法；
- win7 的 `backend/ruff.toml` 已在 `ignore` 中列出 `UP038`，该分支上这条
  `noqa` 冗余但无害——与文件内既有 4 处同款 `noqa` 同性质。

保留冗余 `noqa` 的目的是让 `llm_client.py` 在两个分支保持**字节级一致**，
避免后续 cherry-pick 产生无谓冲突。

## 重试契约

### 首字后不重试

流式路径 `chat_stream_events()` 的重试循环有一条硬约束：**一旦向下游
yield 过任何增量（content 或 reasoning），失败即刻终止，不重试、不降级**。

```python
nothing_yielded = not content_parts and not reasoning_parts
if not nothing_yielded:
    raise
```

原因：增量已实时下发给用户（`agent.run_loop` 的 `_saw_content_delta` 契约），
换模型从零重放会造成内容重复 / 拼接错乱。

因此本次修复只覆盖**首字前**的中断：

| 场景 | 行为 |
| --- | --- |
| 连接被拒（`ConnectError`） | 重试 |
| 超时（`TimeoutException`） | 重试 |
| HTTP 429 / 5xx | 重试 |
| **首字前 chunked 中断（`RemoteProtocolError`）** | **重试**（本次修复） |
| 首字后 chunked 中断 | 直接终止（契约不变） |

### fallback_model 降级

主模型重试耗尽后，若配置了 `fallback_model` 且错误类型可重试，
会换模型再来一轮（每个 client 实例至多一次）。鉴权 / 参数类错误
（`AUTH_FAILED`、`PARSING` 等）换模型无济于事，直接抛出。

## 重试参数

重试次数与退避时长全部**可由用户在设置 UI 调整**（设置 → 基础 → LLM 重试）。
四组数值参数 + 额外重试状态码多选恒定显示在主区（不再折叠于「高级选项」），每项旁标注「默认 / 已自定义」。

| 设置项 | 键名 | 默认值 | 有效范围 |
| --- | --- | --- | --- |
| 最大尝试次数 | `llmRetryMaxAttempts` | 5 | 1–100（整数） |
| 退避基数（秒） | `llmRetryBaseDelayS` | 2.0 | 0–600 |
| 最大退避（秒） | `llmRetryMaxDelayS` | 60.0 | 1–3600 |
| 重试总时长预算（秒） | `llmRetryTotalBudgetS` | 300 | 0–86400；0 = 不限 |
| 额外重试状态码 | `llmRetryStatusCodes` | `[403]` | 400–599 整数数组（去重，≤20 个）；空数组 = 不额外重试 |

默认值由 `backend/core/retry_defaults.py::RETRY_DEFAULTS` **唯一定义**；
前端 `src/entities/setting/types.ts::DEFAULT_SETTINGS` 必须逐项一致，
由契约测试 `backend/tests/contract/test_retry_defaults_contract.py` 锁死。
取值域同样定义在该模块的 `RETRY_RANGES` 中，写入侧校验与运行时回退共用一份。

默认值的依据：

- `maxAttempts = 5`（含首次 → 4 次重试），覆盖瞬时抖动 / 网关 502；
- `baseDelay = 2.0s`：1s 对刚超时 60s 的上游等于无退避；
- `maxDelay = 60.0s`：与 `llmProxyTimeoutS` 默认 60s 同量级，并消除旧版前后端
  15.0 / 30.0 的漂移；
- `totalBudget = 300s`：5 次 × 60s 在途时间；预算须 ≥ 在途总量，否则重试
  还没跑完就被收口。

几点语义说明：

- `llmRetryMaxAttempts` 是**总尝试次数**（含首次请求），默认 5 = 首次 + 4 次重试；
  **最小值为 1**（0 不再表示禁用；不想重试请设为 1）。
- `llmRetryBaseDelayS` 不能大于 `llmRetryMaxDelayS`；不满足时运行时会双双回退默认
  并记 warning。
- 写入侧只校验**本次提交的 payload**，不校验合并后的存量树——历史存量的非法值
  不会让用户改无关字段也提交不了。

配置读取顺序（`backend/core/retry_defaults.py::resolve_retry_settings()`）：

```
环境变量 > app_settings（设置 UI 落库） > RETRY_DEFAULTS
```

> 历史文档曾写作 `app_settings > 环境变量`，与实现不符；环境变量在旧实现中
> 也是最后写入、实际优先的一方，此处按代码修正。

环境变量为 `SAGE_LLM_RETRY_MAX_ATTEMPTS` / `SAGE_LLM_RETRY_BASE_DELAY_S` /
`SAGE_LLM_RETRY_MAX_DELAY_S` / `SAGE_LLM_RETRY_TOTAL_BUDGET_S`，用于调试 / 测试，
同样受取值域约束。类型 / 范围非法时**记 warning 并回退默认**，不会静默丢弃。

### 配置摘要可见性（2026-11-03）

`backend/chat/env_context.py` 注入 LLM 的 `<current-configuration>` 块中，
重试参数（含额外重试状态码）恒定列出并标注来源（用户设置 / 环境变量 / 默认），例如：

```
- llmRetryMaxAttempts: 5 (来源: 默认)
- llmRetryBaseDelayS: 2.0s (来源: 用户设置)
```

这样 LLM 能区分「用户显式设置」与「回退默认」，不会再依据被截断的上下文
推断为"未显式设置"。摘要与运行时共用 `resolve_retry_settings()`，避免两边口径分叉。

退避时长（`_retry_backoff_seconds()`）：

```python
if err.retry_after:                      # 429 的 Retry-After 优先
    return min(float(err.retry_after), max_delay)
return min(base_delay * (2 ** (attempt - 1)), max_delay)
```

即指数退避 `base × 2^(attempt-1)`，单次封顶 `max_delay`。

## 前端可见性

重试发生时，`llm_client` 通过 `retry_callback` / 流式 `"retry"` 事件推送
`RetryEvent`（含 `attempt` / `max_attempts` / `error_type` / `error_message` /
`delay`），由 `agent.run_loop` 转成 `AgentEvent` 经 SSE 下发，前端展示
「重试中」横幅。本章修复的效果正是让 chunked 中断走到这条通道，而不是
静默失败。

## 测试覆盖

| 文件 | 用例 |
| --- | --- |
| `backend/tests/unit/test_llm_client_errors.py` | `test_remote_protocol_error_raises_network_error`、`test_read_error_raises_network_error` |
| `backend/tests/unit/test_llm_client_stream_errors.py` | `test_stream_remote_protocol_error_raises_network_error` |

用例覆盖 `chat()`（非流式）与 `chat_stream_events()`（流式）两条路径，
断言错误类型为 `LLMErrorType.NETWORK` 且 message 保留原始 httpx 文本。

`test_llm_client*.py` 共 8 个文件 93 个用例全部通过；
`backend/tests/unit` 全量 11790 passed / 5 failed（均为既有环境性失败，无回归）。

## 排查提示

再遇到"重试不触发"类问题，先看 `llm_client.py` 的 `_raise_classified_error()`
分类链：任何 `httpx.TransportError` 子类的网络层失败都应归 `NETWORK`，
否则会落进 `UNKNOWN` 而静默跳过重试。分类口径以
`backend/tools/http_factory.py` 的 `RETRYABLE_EXCEPTIONS` 为参照。

## 代理上游超时（2026-10-28）

### 背景

`backend/api/llm_proxy_routes.py` 的 LLM 反向代理在转发上游模型请求时，
把 httpx 的 read timeout **硬编码为 60 秒**。`httpx.Timeout(60)` 的语义是
「两次收到字节之间的最大间隔」，流式响应只要字节持续流动就不会触发
（Win7 实测成功请求最长 238s），但企业网关偶发 >60s 不出字即被切断，
前端报「LLM 连接中断：incomplete chunked read」。

### 可配置化

新增 `app_settings.llmProxyTimeoutS`（UI 位置：设置 → 基础 → LLM 代理超时），
读取优先级：

```
app_settings.llmProxyTimeoutS  >  env SAGE_LLM_PROXY_TIMEOUT_S  >  默认 60s
```

| 属性 | 值 |
| --- | --- |
| 键名 | `llmProxyTimeoutS` |
| 后端默认 | 60 |
| UI 范围 | 5–1800 秒 |
| 生效时机 | 每次上游请求（next-request） |
| 非法值处理 | 一律回退上一级，永不抛错 |

实现函数 `backend/api/llm_proxy_routes.py` 的 `_proxy_timeout_seconds()`，
两处 `httpx.Timeout(PROXY_TIMEOUT_SECONDS)` 已改为函数调用。

### 与流式开关的耦合

关闭「流式输出」后，上游改为走 `LLMClient.chat()`（非流式），
完整响应返回前没有任何字节——`httpx` 的 read timeout 必须大于
**整段生成耗时**。UI 文案已明确提示：关闭流式后建议把代理超时调到 300 秒以上。

## 流式输出开关（2026-10-28 修复）

### 死设置修复

`app_settings.streaming` 此前是「死设置」——前端只做持久化、展示、审计快照，
后端只白名单化并注入给 LLM 的配置摘要，**没有任何代码消费它**。用户关闭
「流式输出」后上游仍收到 `stream: true`。

修复：`backend/core/legacy/agent.py` 新增模块级函数
`_streaming_enabled_from_settings()`，`SageAgent._should_stream()` 在 env 判定后、
`stream_unsupported` 判定前插入设置读取分支。

### 优先级

```
env SAGE_LLM_STREAMING ∈ {0,false,off,no}  → 禁用（调试/测试用，最高优先级）
app_settings.streaming === false           → 禁用（本次新增）
llm_client.stream_unsupported === True     → 禁用（失败后自动回退）
其余                                       → 启用
```

读取失败一律回退为启用，避免配置库异常把整条聊天链路降级成非流式。

## 续写能力现状

「续写」（Resumable Streaming / Continue-After-Disconnect）在协议层**不支持**：

1. OpenAI 兼容 SSE 协议不带事件 ID（`Last-Event-ID`），无法定位断点
2. 上游网关（Ollama / LM Studio / Higress / 企业网关）无 replay buffer
3. LLM 自回归生成无法从中间 token 续采样（需 KV cache 持久化 + 续采样接口）

当前架构下，正确的解法是**延长超时**（本次改动）而非续写。如需续写能力，
需上游模型/网关全链路改造，不在 Sage 单侧可控范围。

## upstream_timeout 504 的可操作分类（2026-10-30）

Sage 自己的 LLM 代理在等待上游超时时返回 504，响应体为
`{"detail":{"type":"upstream_timeout",...}}`。`_raise_classified_error()`
现在会读取错误响应体，命中 `upstream_timeout` 时归类为 `TIMEOUT` 并给出
可操作文案（提示调大「设置 → 基础 → LLM 代理超时」，即
`llmProxyTimeoutS`）。流式路径在 `raise_for_status()` 前先 `aread()`
错误体，否则 `.text` 不可读、分类拿不到该标记。

普通 504（无 `upstream_timeout` 标记）仍归 `SERVER_ERROR`。

## 自动重试总时长预算（2026-10-30）

`chat()` 与 `chat_stream_events()` 的重试循环新增墙钟预算：
从首次尝试起算，退避前的累计耗时超过预算即停止，并用最后一次错误类型
抛出（消息追加「自动重试累计超过 Ns 总时长预算，已停止」）。

| 项 | 值（2026-11-03 起） |
| --- | --- |
| 默认预算 | 300 秒 |
| 配置入口 | 设置 → 基础 → LLM 重试 → 重试总时长预算（`app_settings.llmRetryTotalBudgetS`，0–86400，0 = 不限） |
| 环境变量 | `SAGE_LLM_RETRY_TOTAL_BUDGET_S`（优先于 app_settings；0 = 不限，非法值回退默认并记 warning） |
| 作用范围 | 非流式 + 流式两条重试循环 |

原因：代理超时类 504 每次尝试本身就要等满代理超时（默认 60s），
旧行为下 10 次重试可累计卡住约 10 分钟。

## 非流式重试事件的可见性（2026-10-30）

非流式 `chat()` 的 `retry_callback` 在 `agent.run_loop` 中只能暂存，
旧实现仅在 `chat()` 正常返回后补发——重试耗尽抛异常时补发代码不执行，
前端完全看不到「重试中」。现在失败路径会先补发所有暂存重试事件再抛出。
流式路径仍是实时的。

## 重试预算/次数可见性（2026-11-02，PR #2812 / #2815）

背景：用户把「重试次数」设为 10，429 场景下只重试了约 3 次。参数本身生效，
真正截断的是总时长预算（上游 `Retry-After` ≈ 60s，`llmRetryMaxDelayS` 封顶
60s，180s 预算 ÷ 60s ≈ 3 次），但 UI 无法看出预算截断。

### 事件字段

`RetryEvent` 新增两个可选字段，两条重试循环（`chat()` / `chat_stream_events()`）
用同一口径填充：

```python
budget_total_s: Optional[float] = None      # 0 / 未配置时为 None
budget_remaining_s: Optional[float] = None  # 本次等待后剩余预算，>= 0
```

`agent.py` 中流式与非流式两条分发路径统一调用 `_retry_info_from_event(ev)`
构造 `retry_info`——避免重复内联构造导致字段漂移（非流式回退路径曾漏发预算
字段）。前端 `RetryInfo` 增加同名可选字段，`RetryBanner` 在
`budget_remaining_s != null` 时渲染「剩余预算 N 秒」。

### 预算耗尽消息

```
{原始消息}（已尝试 {attempt}/{max_attempts} 次后停止：本次重试还需等待 {delay:.0f}s，
加上此前累计等待将超过 {total_budget:.0f}s 总时长预算。可在「设置 → 基础 → LLM 重试」
调大总时长预算或降低最大退避）
```

### 次数语义与 429 分类

- `llmRetryMaxAttempts` 是**总尝试次数（含首次请求）**：10 = 首次 + 9 次重试；
  **最小值为 1**（0 会被写入侧校验拒绝；不想重试请设为 1）。默认值 5。
  设置页文案与搜索索引已同步为「最大尝试次数」。
- `RATE_LIMITED` 分类现在回传 `status_code=429`（此前只有 401 回传状态码），
  下游可据此区分限流与其他失败。

### 设置保存失败可见化

`saveSettings` 改用 `setSettingsStrict` 并返回 `Promise<boolean>`
（后端确认才算成功）；唯一调用方 `settingsStore.updateSettings` 在返回 `false`
时弹出 `toast.error('settings.save_failed_sync')`，5 秒节流避免连点刷屏。
文案由纯 TS 模块 `src/shared/lib/i18n/translations.ts` 的 `translateStatic()`
提供（Electron 主进程构建链不能引用 `.tsx` 的 i18n Provider）。

## 额外可重试状态码（2026-12-22）

内置可重试集合（429 / 5xx / 超时 / 网络）不变、不可关；新增设置
`llmRetryStatusCodes`（设置 → 基础 → LLM 重试 → 「额外重试状态码」多选，
默认 `[403]`）让用户把通用 4xx 纳入同一套指数退避重试。

- **候选**：400 / 403 / 408 / 409 / 422（UI 复选框组，多选，升序去重存储）。
  401 不提供选项且永不重试（`AUTH_FAILED`）。
- **谓词**：`_is_retryable_error()` 取代原先散落的
  `llm_err.type in _RETRYABLE_ERROR_TYPES` 判断（`chat()` / `chat_stream_events()`
  的重试判定、fallback_model 降级判定、`_should_failover()` 共用）。
- **永不重试的例外**：上下文溢出（`CONTEXT_OVERFLOW`）、模型不支持图片输入
  （`LLMError.non_retryable=True`）、LLM 代理安全拦截 403
  `blocked_provider_target`（`non_retryable=True`）。`non_retryable` 错误同样不参与
  端点故障转移。
- **故障转移一致**：勾选的状态码重试耗尽后与 429/5xx 一样切换下一端点；
  既有「403 直切」语义保留（取消勾选 403 也不回归）。
- **配置链**：`retry_defaults.py` 新增 `RETRY_STATUS_CODES_KEY` /
  `DEFAULT_RETRY_STATUS_CODES` / `RETRY_STATUS_CODES_RANGE`(400–599) /
  `RETRY_STATUS_CODES_MAX`(20)；env `SAGE_LLM_RETRY_STATUS_CODES="400,403"` 最高优先；
  `SettingsPayload`/`LegacySettingsPayload`、`LEGAL_TOP_KEYS`、`ALIASES`
  （`llm_retry_status_codes`）、`config_tool`、`env_context` 摘要与前端
  `DEFAULT_SETTINGS` / `TOP_KEYS` 同步。写入侧非法值被拒（HTTP 422，字段级错误）。

## 流式代理超时对齐（2026-12-24）

### 背景

用户偶发：

```
LLM 连接中断: peer closed connection without sending complete message body
(incomplete chunked read)
```

即 `httpx.RemoteProtocolError`（分类 `NETWORK`）。根因是**两层超时口径不一致**：

- 聊天请求默认经本机 LLM 代理（`LLMClient.use_proxy=True`）。代理上游 httpx 的
  read 超时取自 `llmProxyTimeoutS`，**默认 60s**（见上文「代理上游超时（2026-10-28）」）。
- `LLMClient` 给单次请求的超时是动态计算的 `compute_dynamic_timeout()`
  （60s × (1+上下文/1000) × 模型因子，上限 `llmTotalTimeoutS`：后端兜底 300s /
  前端默认 1800s）。

外层允许等 300–1800s，内层代理 60s 收不到字节就掐断。流式响应头/首个 chunk
已发出后代理无法再改状态码，只能异常中止 chunked 响应 → 调用方读到不完整
chunked 流。首字前中断会走 `NETWORK` 重试（但每次仍可能被同一 60s 截断，直到
重试预算耗尽）；**首字后中断**按「已产出增量不可重放」契约直接失败，用户看到
该报错。

### 方案：请求预算头把总时限统一到最外层 LLMClient

- **内部头 `X-Sage-LLM-Timeout-S`**（已入 `PROXY_INTERNAL_HEADERS`，不转发上游）：
  `LLMClient._proxy_timeout_headers()` 在 `use_proxy=True` 时随 `chat()` /
  `chat_stream()` / `chat_stream_events()` 的每次请求携带该次尝试的超时预算
  （`attempt_timeout` 或 `config.timeout`）；`use_proxy=False`（单测直连）不发送。
- **代理解析**：`_request_upstream_timeout_seconds(header_value)` — 合法正有限
  浮点 → `min(max(预算 + 5, 5), 21600)`（**+5s 宽限**保证外层 LLMClient 的
  deadline 总是先触发，超时以 `TIMEOUT` 语义暴露并有可操作文案，而不是 chunked
  流中断）；缺失/非法/非正/NaN → 回退 `_proxy_timeout_seconds()`
  （app_settings.llmProxyTimeoutS > env > 默认 60s）。
- **两条路径统一**：流式 `_proxy_streaming(..., upstream_timeout_s=...)` 与非流式
  `_client_for_resolved_address(address, timeout_seconds=...)` 都使用解析后的超时。
- **语义变化**：`llmProxyTimeoutS` 对聊天请求不再是有效截止点（由 LLMClient 的
  动态超时 + 重试预算负责）；仅作测试连接等不带预算头的代理请求的兜底。设置
  UI 文案（zh/en）已同步。

### 可操作文案与诊断日志

- `RemoteProtocolError` / `ReadError` / `WriteError` 分支保留原始 httpx 文本并
  追加提示（「若反复出现，多为上游或网关长时间无输出被断开，可稍后重试、更换
  端点/网络，或检查上游网关的读超时配置」）。
- `llm_proxy streaming upstream interrupted` 日志补充 `(<异常类型>: <脱敏摘要>)`：
  `_safe_exception_summary()` 把 URL → `<url>`、`Authorization: ...` → `<redacted>`、
  `Bearer ...` → `Bearer <redacted>` 并限长 200。排查时可据此区分：`ReadTimeout`
  （代理侧读超时）/ `RemoteProtocolError`（上游/网关断）/ `CancelledError`
  （调用方放弃）。

### 测试覆盖

| 文件 | 用例 |
| --- | --- |
| `backend/tests/unit/test_llm_proxy_timeout_alignment.py` | 预算头解析（宽限/夹取/回退）、异常摘要脱敏、超时透传、流式中断日志脱敏 |
| `backend/tests/unit/test_llm_client_proxy_timeout_header.py` | 三处请求携带预算头 / `use_proxy=False` 不携带 / 错误文案提示 |
| `backend/tests/integration/test_llm_proxy_routes.py` | 预算头不透传上游；流式/非流式路由按预算头对齐超时（300 → 305） |

## 流中断 partial 落库 +「继续生成」与错误文案口径统一（2026-12-24）

前序章节留下的两项后续的落地。

### 首字后中断：partial 落库 +「继续生成」

- **后端落库**（`backend/api/legacy_routes.py` producer finally）：partial 落库条件由
  「仅用户中断（RT7）」扩展到「非取消的失败终态」——`not _cancelled_by_user` 且
  非 `suspended`、`run_outcome != "completed"`、`_producer_error is not None`，且
  当前未完成 step 有 `streamed_partial_parts`。失败路径：
  - 正文不 strip、不加 `[已中断]` 尾标（与前端 live 内容逐字节一致，`(role, content)`
    对账可精确命中；装饰会污染下一轮 LLM 上下文）；
  - `finish_reason="interrupted"`，`reasoning_content` 保留当前 step 已累积推理；
  - 首字前失败无 `streamed_partial_parts` → 不落库（行为不变）；自然完成 / suspended
    不落 partial；已完成 step 仍由 `step_done` 单独落库，不重复。
- **前端展示**：
  - `TruncationNotice.tsx` 支持 `finish_reason="interrupted"`：显示
    `chat.interrupted_notice`（「生成中断，内容可能不完整」）+ 同一「继续生成」按钮
    （`data-testid="message-interrupted"`，按钮仍只在会话最后一条非流式消息出现）；
  - `useChat.ts`：`sendMessage` 闭包记录 `streamFailed`（onError / 启动 catch 置位），
    `finishStream` 在本轮失败且有真实正文时写 `finish_reason: 'interrupted'`；
  - `chatStreamRuntime.ts` `finishReattach`：重接遇到 failed 且已有累积正文时保留
    正文并标记 interrupted（不再用 `[错误] …` 覆盖）。
- 「继续生成」复用既有 `handleContinue`（发送 `chat.continue_prompt` 用户消息），
  续写请求带上 partial assistant 行作为上下文。协议层断点续传仍不支持（见上文
  「续写能力现状」），这是应用层续写。

### 错误文案口径统一（errorMapping.ts）

`mapLLMErrorToText` 新增 `PREFER_DETAIL_TYPES = {network_error, timeout,
server_error, parsing_error, unknown}`：这些类型的后端 `message` 更具体（含排查
提示 / 代理超时可操作文案 / HTTP 状态码 / 图片不支持提示），优先返回 trim 后的
message，空则回退静态文案；`auth_failed` / `rate_limited` 保持静态（后者仍拼
`retry_after` 建议）。REST `llmError` 路径与 SSE failed 透传原始消息的展示口径
由此一致。

### 测试覆盖

| 文件 | 用例 |
| --- | --- |
| `backend/tests/integration/test_chat_stream_persist.py` | 首字后 LLMError 中断 → partial 落库（content 原样、`finish_reason="interrupted"`、会话 failed）；首字前失败不落 partial |
| `src/widgets/chat/__tests__/Message.readingR2.test.tsx` | `finish_reason="interrupted"` 提示与「继续生成」按钮 |
| `src/features/send-message/__tests__/useChat.finishReason.test.ts` | 流失败后写 `finish_reason='interrupted'`；首字前失败不写 |
| `src/features/send-message/__tests__/useChat.reattach.test.tsx` | 重接 failed 保留已累积正文 + interrupted 标记 |
| `src/shared/lib/errorMapping.test.ts` | detail 优先（network/timeout/server/parsing/unknown）、空回退、auth/rate_limited 静态 |

### 后续

- 协议层断点续传（`Last-Event-ID` / KV cache 续采样）：上游网关不支持，不在单侧可控范围。
