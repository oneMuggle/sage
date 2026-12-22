# LLM 自动重试错误类型扩展（可配置状态码多选）

> 日期：2026-12-22
> 分支：`feat/llm-retry-status-codes`
> 状态：实施中

## 背景与目标

当前 LLM 自动重试只覆盖内置可重试类型：429 限流、5xx 服务端错误、超时、网络中断
（`backend/core/legacy/llm_client.py` 的 `_RETRYABLE_ERROR_TYPES`）。
400 / 403 均被分类为 `UNKNOWN`，不重试；403 仅在开启端点故障转移时触发
「直接切下一端点」（`_should_failover`），400 则既不重试也不切换。

用户实际使用中会遇到 400（如网关/上游瞬时拒绝）希望重试，同时希望状态码可配置、
默认勾选 403、支持多选。

**目标**：

1. 新增设置 `llmRetryStatusCodes`（HTTP 状态码多选，默认 `[403]`），勾选的状态码
   在错误分类为「通用 UNKNOWN 且 status_code 命中」时进入同一套指数退避重试。
2. 内置可重试集合（429 / 5xx / 超时 / 网络）保持不变、不可关。
3. 分类例外不被破坏：上下文溢出（400/413/422 命中溢出特征串 → `CONTEXT_OVERFLOW`）
   与「模型不支持图片」（`non_retryable`）即使勾选 400 也不重试；401（`AUTH_FAILED`）
   永不重试；LLM 代理 `blocked_provider_target` 403 标记 `non_retryable` 不重试。
4. 故障转移一致：勾选的状态码视同可重试错误，重试耗尽后同样参与端点切换。

## 涉及的文件与模块

| 层 | 文件 |
| --- | --- |
| 后端 SSoT | `backend/core/retry_defaults.py` |
| 错误类型 | `backend/core/errors.py`（`LLMError.non_retryable`） |
| 重试引擎 | `backend/core/legacy/llm_client.py` |
| API schema | `backend/api/settings_models.py` |
| 白名单+校验 | `backend/data/settings_canonicalizer.py` |
| 配置工具 | `backend/tools/config_tool.py` |
| 环境摘要 | `backend/chat/env_context.py` |
| 前端类型 | `src/entities/setting/types.ts`、`src/entities/setting/storage.ts` |
| 设置 UI | `src/pages/settings/BasicTab.tsx`、`settingsAuditExports.ts`、`settingsSearchEntries.ts` |
| i18n | `src/shared/lib/i18n/locales/{zh,en}/settingsUi.ts` |
| 契约/单测 | `backend/tests/contract/test_settings_schema_parity.py`、`backend/tests/contract/test_retry_defaults_contract.py`、`backend/tests/unit/core/test_retry_defaults.py`、`test_llm_client_retry_settings.py`、`backend/tests/unit/test_llm_retry.py`、`test_env_context.py`、`backend/tests/unit/test_config_tool.py`、`src/pages/settings/__tests__/BasicTab.test.tsx`、`src/entities/setting/__tests__/storage-sanitize.test.ts` |
| 文档 | `docs/user-manual/20-settings.md`、`docs/technical/176-endpoint-failover.md` |

## 技术方案

### 1. `backend/core/retry_defaults.py`（SSoT 扩展）

新增常量（`RETRY_KEYS` / `RETRY_DEFAULTS` / `RETRY_RANGES` 仍指四个数值键，
契约测试 `test_retry_defaults_contract.py` 不变）：

```python
RETRY_STATUS_CODES_KEY = "llmRetryStatusCodes"
DEFAULT_RETRY_STATUS_CODES: Tuple[int, ...] = (403,)
RETRY_STATUS_CODES_RANGE: Tuple[int, int] = (400, 599)
RETRY_STATUS_CODES_MAX = 20
_ENV_RETRY_STATUS_CODES = "SAGE_LLM_RETRY_STATUS_CODES"  # 逗号分隔，如 "400,403"
```

- `_parse_status_codes(raw, *, from_env: bool) -> Optional[Tuple[int, ...]]`：
  - `from_env=True` 接受逗号/空白分隔字符串；`from_env=False`（app_settings /
    写入侧）只接受 list/tuple。
  - 元素须为非 bool 整数（列表内允许整数值 float），400–599；去重升序；长度 ≤ 20。
  - 空数组合法（= 不额外重试任何状态码）。非法返回 None。
- `RetrySettings` 增加字段 `retry_status_codes: FrozenSet[int]`；
  `resolve_retry_settings` 按 env > app_settings > default 三级解析，
  非法值 `logger.warning` 回退默认（与数值键同语义），`sources` 增加该键。
- `validate_retry_values`（写入侧，canonicalizer 调用）：payload 含
  `llmRetryStatusCodes` 时按 `from_env=False` 严格校验，非法抛
  `RetrySettingsValueError("llmRetryStatusCodes", ...)`（HTTP 400）。

### 2. `backend/core/errors.py`

`LLMError` 增加字段 `non_retryable: bool = False`（后端内部标记，`to_dict` 不变）。
用于「分类为 UNKNOWN 但语义上永久失败」的错误，即使状态码在配置集合内也不重试。

### 3. `backend/core/legacy/llm_client.py`

- `_raise_classified_error`：
  - 图片不支持分支：`LLMError(..., non_retryable=True)`；
  - 403 分支：读取响应体，命中 `blocked_provider_target`（LLM 代理安全拦截）
    → `LLMError(UNKNOWN, ..., status_code=403, non_retryable=True)`；
  - 其余 4xx（含通用 400 / 403）维持 `UNKNOWN` + `status_code`，`non_retryable=False`。
- 新谓词：

  ```python
  def _is_retryable_error(llm_err: LLMError, retry_status_codes: FrozenSet[int]) -> bool:
      if llm_err.type in _RETRYABLE_ERROR_TYPES:
          return True
      return (
          llm_err.type == LLMErrorType.UNKNOWN
          and llm_err.status_code in retry_status_codes
          and not llm_err.non_retryable
      )
  ```

- `_retry_settings()` 返回值扩为 5 元组：
  `(max_attempts, base_delay, max_delay, total_budget, retry_status_codes)`。
- `chat()` / `chat_stream()`：两处重试判定与 fallback_model 降级判定改用
  `_is_retryable_error(...)`（传入本跳 `retry_status_codes`）。
- `_should_failover(llm_err, retry_status_codes=frozenset())`：
  可重试（含配置状态码）或 `AUTH_FAILED` → True；保留既有 `status_code == 403`
  直切语义（不因取消勾选 403 而回归）。

### 4. 设置透传链路（沿用现有重试参数 4 处同步惯例）

- `backend/api/settings_models.py`：`SettingsPayload` / `LegacySettingsPayload`
  各加 `llmRetryStatusCodes: Optional[List[int]] = None`。
- `backend/data/settings_canonicalizer.py`：`ALIASES` 加
  `"llm_retry_status_codes": "llmRetryStatusCodes"`；`LEGAL_TOP_KEYS` 加
  `"llmRetryStatusCodes"`（写入校验走 `validate_retry_values`）。
- `backend/tools/config_tool.py`：`_ALLOWED_GENERAL_FIELDS` 加键 + 校验
  （int 列表、400–599、去重后 ≤ 20）。
- `backend/chat/env_context.py`：`_retry_config_lines` 增加一行生效值 + 来源。
- `src/entities/setting/types.ts`：`AppSettings.llmRetryStatusCodes: number[]`；
  `DEFAULT_SETTINGS.llmRetryStatusCodes: [403]`；导出
  `LLM_RETRY_STATUS_CODE_OPTIONS = [400, 403, 408, 409, 422]`。
- `src/entities/setting/storage.ts`：`TOP_KEYS` 白名单加 `'llmRetryStatusCodes'`
  （不进 `RETRY_LIMIT_KEYS`，数组不做数值 clamp）。
- `src/pages/settings/BasicTab.tsx`：「LLM 重试」section 在预算行后新增
  「额外重试状态码」SettingRow（anchor `llmRetryStatusCodes`）：
  复选框组 + 来源徽标（`RetrySourceBadge` 泛化支持数组比较）+ audit 快照/JSON
  补行；`data-testid="settings-llm-retry-status-codes"`，每个选项
  `settings-llm-retry-status-code-<code>`。点击后按升序去重写回
  `updateSettings({ llmRetryStatusCodes })`。
- `settingsAuditExports.ts`：collect 传入 `llmRetryStatusCodes`。
- `settingsSearchEntries.ts`：新增搜索条目。
- i18n zh/en：`settings.basic.retry_status_codes_label/desc`、
  `settings.basic.retry_status_code.{400,403,408,409,422}`。

### 5. UI 语义

- 选项：400 请求错误 / 403 禁止访问（默认勾选）/ 408 请求超时 / 409 冲突 /
  422 无法处理。
- 描述明确：429 / 5xx / 超时 / 网络始终重试不可关；勾选的 4xx 走同一套退避；
  上下文溢出与不支持的图片输入不会重试。401 不提供选项且后端永不重试。

## 实施步骤

- [x] 步骤 1：`retry_defaults.py` 扩展（常量 + 解析 + `RetrySettings` 字段 +
      `validate_retry_values` 分支）+ 单测 `test_retry_defaults.py`
- [x] 步骤 2：`errors.py` 加 `non_retryable`；`llm_client.py` 分类标记 +
      `_is_retryable_error` 谓词 + `_retry_settings` 5 元组 + 两处循环/降级/
      `_should_failover` 接线；更新 `test_llm_client_retry_settings.py`、
      `test_llm_retry.py`，新增状态码重试用例
      （新增 `test_llm_retry_status_codes.py`；实现期间补充：
      `non_retryable` 错误同样不参与故障转移）
- [x] 步骤 3：设置链路后端（settings_models / canonicalizer / config_tool /
      env_context）+ 契约测试 `test_settings_schema_parity.py` 与相关单测
- [x] 步骤 4：前端类型/存储/UI/i18n/审计/搜索 + 前端单测
- [x] 步骤 5：文档更新（用户手册 20-settings、技术文档 176、技术文档 101）
- [x] 步骤 6：全量验证（pytest 相关套件 + vitest 相关文件 + tsc）
- [ ] 步骤 7：提交、push、PR、CI；合并后 cherry-pick 同步 release/win7

## 风险评估与依赖

- **误伤真参数错误**：400 开启后真正请求错误会重试至预算耗尽 → 默认只勾 403，
  400 由用户显式开启，预算参数仍兜底。
- **溢出/图片错误误重试**：靠 `CONTEXT_OVERFLOW` 类型 + `non_retryable` 标记 +
  谓词限制在 `UNKNOWN` 类型三重防护。
- **前后端漂移**：schema parity 契约测试 + `test_retry_defaults_contract.py`
  锁死白名单与默认值。
- **win7 py38**：只用 `typing.FrozenSet/Tuple/List`，禁止 PEP 585/604。
- **既有测试契约变更**：`_retry_settings()` 4 → 5 元组，更新对应断言。
