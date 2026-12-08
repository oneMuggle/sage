# 上下文管理 P0 批次：缓存断点、防压缩风暴、压缩后状态与核算精度

> 对标调研来源：`/home/fz/project/agent` 下 8 个项目（hermes-agent、pi、openclaw、opencode、ZCode、minimax-code、deepseek-harness、claw-code）第三轮复盘（2026-12-08）。调研结论已写入长期记忆 `sage-context-mgmt-agent-projects-survey.md` 末段。

## 1. 背景与目标

sage 的上下文管理主干（5 层渐进压缩、7 节摘要、prepared compaction、确定性 floor + 锚点账本、三级 fail-open、技能冻结窗口、read 去重、记忆五层预算、窗口派生阈值）已经完整，前两轮 P0–P2 全部落地。第三轮复盘的剩余价值集中在四块，本批次取其中**低成本、高收益、互不耦合的 8 项**：

1. **Anthropic 消息级滚动缓存断点**——当前请求只在 system 首段挂 `cache_control`（`backend/adapters/out/llm/anthropic_provider.py:85-125`），system 之后的对话历史每轮不缓存；hermes/openclaw/pi 均做滚动消息断点。这是单笔性价比最高的成本优化。
2. **rapid-refill 从告警升级为拦截**——`CompactionGuard` 在生产路径只打 warning（`chat_session_lifecycle.py:560-573`、`agent.py:2196-2203`），`should_skip` 只在无生产调用者的 `prepare_async` 中使用。需在自动压缩路径真正生效，且拦截时降级到零 LLM 的确定性 floor，保证上下文仍然收缩。
3. **压缩检查点携带运行中工作清单**——压缩后模型不知道还有哪些后台 job / 子代理在跑（opencode `<subagents>/<background-work>`、minimax checkpoint 附录）。sage 有 JobRegistry，注入成本极低。
4. **压缩后文件读状态提示**——已有 `<read-files>/<modified-files>` 与 read 去重重置；缺"文件内容已被摘要，继续编辑前请重新读取"的显式提示（ZCode post-compaction reminders 的简化子集）。
5. **视觉 token 维度化计价 + 请求媒体预算**——当前媒体块固定 1000 token（`token_estimator.py:26-29`），大截图低估最高约 4.8 倍（minimax `visual-token-pricing.ts` 上限 4784）。
6. **CJK 分级估算**——当前只覆盖 U+4E00–U+9FFF（`token_estimator.py:78-85`），扩展 A / 假名 / 谚文 / 全角标点按 1/3.5 计，中文场景系统性低估（openclaw `cjk-chars.ts`）。
7. **usage anchor 硬化**——当前只记末条消息指纹 + `prompt_tokens`、内存态、回溯任意位置（`token_meter.py:147-193`）；升级为整段前缀指纹 + `base_count` 定位 + 计入 completion + 模型键隔离（hermes `usage_anchor.py`）。
8. **compaction floor 修正包**——旧 `<compaction-floor>` 在增量摘要时残留（`extract_previous_summary` 只剥文件操作（`compaction.py:502-523`））；LLM 摘要失败降级不带旧摘要正文（`compaction.py:876-906`）；floor/摘要正文未做凭证脱敏（openclaw `compaction-floor.ts` 现行演进）。

**目标**：每轮请求的真实成本下降（缓存断点）、压缩风暴可拦截且不牺牲正确性、压缩后模型保持运行态与文件认知、token 核算误差显著收敛、多代压缩不丢历史且不泄漏凭证。

**非目标**：不改数据库 schema、不改 5 层压缩编排顺序、不对齐 hex `ChatService` 路径、不引入 cache warmer/原生压缩/surface shadowing（v8 另立项）。

## 2. 涉及的文件与模块

| 类型 | 文件 | 内容 |
|---|---|---|
| 修改 | `backend/adapters/out/llm/anthropic_provider.py` | 消息级 `cache_control` 断点 |
| 修改 | `backend/chat/compaction_guard.py` | rapid-refill 连续计数 + 拦截判定 |
| 修改 | `backend/api/chat_session_lifecycle.py` | 守卫接入 + running-work 注入 + floor 降级 |
| 修改 | `backend/api/legacy_session_routes.py` | 手动压缩传入 running-work |
| 新增 | `backend/chat/running_work.py` | 渲染 `<running-work>` 块（读 JobRegistry） |
| 修改 | `backend/chat/compaction_support.py` | 文件操作块追加"压缩后重读"提示 |
| 修改 | `backend/chat/token_estimator.py` | 视觉维度计价 + CJK 范围扩展 |
| 修改 | `backend/core/legacy/agent.py` | 图片请求预算 + anchor 传模型键 |
| 修改 | `backend/chat/token_meter.py` | `UsageAnchor` 前缀指纹/base_count/completion/模型键 |
| 新增 | `backend/chat/credential_redaction.py` | 凭证脱敏纯函数 |
| 修改 | `backend/chat/compaction_floor.py` | 剥离函数 + 凭证脱敏 + 携带旧摘要 |
| 修改 | `backend/chat/compaction.py` | `extract_previous_summary` 剥 floor；`compact_floor_only` 携带旧摘要；`build_summary_message` 脱敏 |
| 修改 | `docs/technical/185-context-management-optimization.md` | 归档本批次机制 |
| 测试 | `backend/tests/unit/test_anthropic_provider_cache.py`（扩展）等 | 见 §5 |

所有改动必须保持 Python 3.8 兼容（无 PEP 585/604 运行时用法，沿用 `typing.List/Optional`）。

## 3. 技术方案

### 3.1 Anthropic 消息级缓存断点

- 常量：`_ANTHROPIC_MAX_CACHE_BREAKPOINTS = 4`、`_MAX_MESSAGE_BREAKPOINTS = 2`。
- `_build_body` 在序列化出 `api_messages` 后，仅当 `enable_cache` 为真时调用
  `_mark_message_cache_breakpoints(api_messages)`：从尾部向前找 `role == "user"` 的消息（含
  tool_result 形态），最多标记 2 条；把 `cache_control: {"type": "ephemeral"}` 挂到该消息
  **最后一个 content block** 上（字符串 content 先转成 `[{"type":"text","text":...}]`）。
- 总断点数 ≤ system 1 + messages 2 = 3，留 1 个余量给 provider 未来的要求。
- 只标记 user 角色：assistant 消息不作为跨请求前缀锚点（thinking/工具调用的重放形状更易漂移）。
- `cache_system_prompt=False`（或模型不支持缓存）时不加任何消息断点。
- 行为不变式：不改消息文本与顺序；仅新增 `cache_control` 字段。

### 3.2 rapid-refill 拦截

- `CompactionGuard` 新增字段 `consecutive_rapid_refills: int = 0` 与常量
  `DEFAULT_MAX_CONSECUTIVE_RAPID_REFILLS = 3`。
- `record(now)`：若距上次压缩 < `cooldown_seconds`，`consecutive_rapid_refills += 1`，否则清零；
  然后更新 `_last_compact_at` 与滑动窗口。
- 新增 `llm_blocked_reason(now) -> Optional[str]`：
  - `consecutive_rapid_refills >= 3` → `"rapid_refill"`（提示"压缩后 30s 内再次填满，已连续 3 次"）；
  - 否则沿用 `should_skip`（冷却期）→ `"cooldown"`；
  - 否则 `None`。
- 接入 `_maybe_auto_compact_session`：命中 `llm_blocked_reason()` 时**跳过 prepared/prefix/字符串摘要**，
  直接 `compact_floor_only(...)`（零 LLM），压缩事件记 `kind=MECHANICAL`、
  `layers_applied=("guard_floor",)`，并打 warning。**不允许"什么都不做"**——那会让超预算
  上下文直进 LLM 请求。
- `guard.record()` 对所有落盘成功的压缩路径统一调用（含 guard_floor），保持节奏感知连续。
- run_loop 的 `_compact_if_over_budget` 无 LLM 层（`preserve_structure=True`），保持现有告警语义；
  `should_skip` 不接入该路径（跳过机械压缩反而制造 400 风险）。

### 3.3 运行中工作清单

- 新模块 `backend/chat/running_work.py`：
  - `RUNNING_WORK_MAX_CHARS = 800`、`RUNNING_WORK_MAX_ITEMS = 8`。
  - `render_running_work(owner_session_id) -> str`：`get_job_registry().list_jobs(owner_session_id)`，
    过滤状态 `pending/running/stopping`；按 `started_at` 新→旧取前 8 条；每行
    `- {kind}: {label}（{status}）`；label 单行化 + 截断 80 字符；整体超 800 字符截断并加
    "（另有 N 条未列出）"。无运行中工作或任何异常 → `""`（best-effort）。
  - 输出块：
    ```
    <running-work>
    ## 压缩时仍在运行的后台工作（此列表比摘要更新；任务完成时会另行通知）
    - agent: 调研 xxx（running）
    </running-work>
    ```
- 注入点统一在 `_persist_compaction`（自动/手动/预计算 splice 三条路径共用的唯一落盘出口）：
  新增可选参数 `running_work_note: str = ""`，非空时把它追加到续接消息 content 末尾。
- 调用方（`_maybe_auto_compact_session`、手动 `compact_session` 路由）在进入 `to_thread`
  前计算 note（JobRegistry 读取留在事件循环线程内），再传给落盘函数。

### 3.4 压缩后文件读状态提示

- `format_file_operations`：当存在 `<read-files>` 块时，在其后追加一行
  `（文件内容在压缩前已被摘要，可能已过期；继续编辑前请重新读取核实）`；
  无读文件时不追加。该函数同时服务 `build_summary_message` 与 `floor_summary_content`，
  一处改动覆盖字符串/前缀/预计算/floor 四条路径。
- read 去重重置已存在（`_reset_read_dedup`），本批次只补"提示模型重读"。

### 3.5 视觉 token 维度化计价

- `token_estimator.py` 新增：
  - `image_dimensions_from_data_url(url) -> Optional[Tuple[int, int]]`：只解码 data URL 前
    64KB base64（约 48KB 二进制），解析 PNG（IHDR）、GIF（逻辑屏）、JPEG（SOF0/1/2）、
    WebP（VP8X/VP8L/VP8）；解析失败返回 `None`。
  - `estimate_image_tokens_from_data_url(url) -> int`：
    `clamp(ceil(w*h/750), 85, 4784)`；解析失败回退 `MEDIA_PART_TOKENS = 1000`。
  - `_media_tokens`：对 `image_url` / `input_image` / Anthropic `source.data` 形态逐个取 URL
    计价；`video` 仍按 1000/块。媒体块正文（base64）仍不计入字符启发式。
- 请求媒体预算（`agent.py` `_inject_images_as_content`）：
  - `_MAX_REQUEST_IMAGE_BYTES = 10 * 1024 * 1024`（base64 后字节）。
  - 从**最新**图片向前累计，超预算时丢弃更早的图片；若有丢弃，在 content 首部插入
    `[已省略 N 张较早图片：请求体积预算]` 文本段。单图被 API 层限制为 4 张/5MiB 解码，
    本预算防御网关 413。

### 3.6 CJK 分级估算

- 用码点区间判定 CJK 家族（统一系数 `_CJK_TOKENS_PER_CHAR = 0.7`，保持基本汉字口径不变）：
  U+3000–303F（CJK 符号/标点）、U+3040–30FF（假名）、U+3400–4DBF（扩展 A）、
  U+4E00–9FFF（基本区）、U+AC00–D7AF（谚文）、U+F900–FAFF（兼容表意）、
  U+FF00–FFEF（全角形式）、U+20000–2FA1F（扩展 B+）。
- ASCII/其他文本仍按 3.5 字符/token。`precise=True`（tiktoken）路径不变。
- 不引入 base64/长数字密集补偿（避免校准风险，记为后续项）。

### 3.7 usage anchor 硬化

- `UsageAnchor` 记录：`prompt_tokens`、`completion_tokens`、`base_count = len(messages)`、
  `prefix_fp`（对 `messages[:base_count]` 逐条 `_message_fingerprint` 再整体 sha256）、
  `model_key`。
- `capture(messages, provider_usage, *, model_key=None)`：`provider_usage` 为 dict
  （`prompt_tokens`/`completion_tokens`）。
- `total_request_tokens(messages, *, model_key=None)`：
  - 锚点无效 → `None`；
  - 双方 model_key 均非空且不等 → `None`；
  - `len(messages) < base_count` 或前缀指纹不匹配 → `None`（不再回溯搜索）；
  - 预测下一次 prompt = `prompt_tokens + completion_tokens + estimate(delta 去掉首条 assistant)`——
    completion 近似"本次响应将进入下一次 prompt 的 token"，首条 assistant 已在 completion 中计过。
- `agent.py` 在 capture 与门控两处传入 `"{provider}:{model}"`；模型切换后旧锚点自然失效。
- 持久化到 session row（hermes 做法）**不在本批次**：sage 的 anchor 随 run 生命周期，
  跨进程收益有限，留待需要时再评估。

### 3.8 compaction floor 修正包

- 新模块 `backend/chat/credential_redaction.py`：
  - `redact_secrets(text) -> str`：保守掩码常见凭证——`sk-...`、`ghp_/gho_/ghs_/ghu_/github_pat_...`、
    `AKIA[0-9A-Z]{16}`、`xox[baprs]-...`、`Bearer <token>`、`api[_-]?key` 赋值、
    `-----BEGIN ... PRIVATE KEY-----` 整段、URL 内 `user:pass@`。替换为 `[已脱敏]`/保留前缀。
  - 所有正则要求足够长度与边界，避免误伤普通文本。
- `compaction.py`：
  - `extract_previous_summary`：在 `strip_file_operations` 之后追加 `strip_compaction_floor`。
  - `build_summary_message`：对 `digest` 先 `redact_secrets` 再包装（摘要落库前的唯一收口）。
  - `compact_floor_only`：提取旧摘要（剥 floor/文件操作后）传给 `floor_summary_content`。
- `compaction_floor.py`：
  - 新增 `strip_compaction_floor(text)`：删除 `<compaction-floor>…</compaction-floor>`；
    无闭合标签时从开标记处截断。
  - `floor_summary_content(messages, previous_summary=None)`：有旧摘要时在正文前插入
    `## 上次摘要` 小节（脱敏、最多 4000 字符）；floor 整体再过一遍 `redact_secrets`。
- 双预算/遥测字段扩展不在本批次（需要 schema/格式化改动），留待 P1。

## 4. 实施步骤

- [x] 步骤 1：任务 1 缓存断点——扩展 `test_anthropic_provider_cache.py`（先写失败用例）→ 实现 → 定向测试绿。
- [x] 步骤 2：任务 2 守卫拦截——新增 `test_compaction_guard_blocking.py` → 实现 guard + 接线 → 定向测试绿。
- [x] 步骤 3：任务 3 running-work——新增 `test_running_work_note.py`（含 `_persist_compaction` 注入）→ 实现模块 + 接线 → 定向测试绿。
- [x] 步骤 4：任务 4 文件重读提示——更新 `test_compaction_floor.py`/新增断言 → 实现 → 定向测试绿。
- [x] 步骤 5：任务 5 视觉计价 + 媒体预算——新增 `test_token_estimator_visual.py`、媒体预算测试 → 实现 → 定向测试绿。
- [x] 步骤 6：任务 6 CJK 范围——新增 `test_token_estimator_cjk.py` → 实现 → 定向测试绿。
- [x] 步骤 7：任务 7 anchor 硬化——扩展 `test_usage_anchor.py`（新语义）+ 更新受影响的 timer 测试 → 实现 → 定向测试绿。
- [x] 步骤 8：任务 8 floor 修正 + 脱敏——新增 `test_credential_redaction.py`、扩展 floor/compaction 测试 → 实现 → 定向测试绿。
- [x] 步骤 9：全量定向回归（chat/api/core/adapters 相关目录）+ ruff + 架构棘轮 baseline；修复回归。
- [x] 步骤 10：更新 `docs/technical/185-context-management-optimization.md`（新增 §8.7），勾选本计划步骤。
- [ ] 步骤 11：提交、推分支、开 PR（main），监控 CI 至绿；随后 cherry-pick 到 release/win7 开第二 PR（py38 兼容扫描 + 各分支 baseline 实测）。

## 5. 测试计划

| 文件 | 用例要点 |
|---|---|
| `backend/tests/unit/test_anthropic_provider_cache.py` | 最近 1–2 条 user 消息挂断点；字符串 content 转 block；tool_result 消息可标记；总断点 ≤4；缓存关闭时无消息断点；消息文本不变 |
| `backend/tests/unit/chat/test_compaction_guard_blocking.py` | 冷却期 → `cooldown`；连续 3 次快速压缩 → `rapid_refill`；非快速压缩清零；`reset` 清空；拦截时自动压缩走 floor 且不调用 LLM（monkeypatch 断言） |
| `backend/tests/unit/chat/test_running_work_note.py` | 运行中 job 渲染 `<running-work>`；终态过滤；上限 8 条与省略标注；超长 label 截断；异常返回空串；`_persist_compaction` 追加 note |
| `backend/tests/unit/chat/test_compaction_floor.py`（扩展） | 有读文件时追加"重读核实"提示；无读文件不追加 |
| `backend/tests/unit/chat/test_token_estimator_visual.py` | 构造已知尺寸 PNG/GIF/JPEG 头 → 期望 token；损坏/未知 → 1000；图片 token 计入 `estimate_messages_tokens` |
| `backend/tests/unit/chat/test_token_estimator_cjk.py` | 基本汉字口径不变；扩展 A/假名/谚文/全角标点按 0.7；混合文本；ASCII 不变 |
| `backend/tests/unit/chat/test_usage_anchor.py`（扩展） | 前缀指纹完全匹配才使用；前缀任一改动返回 None；completion 计入、首条 assistant 跳过；模型键不匹配返回 None；旧用例按新语义更新 |
| `backend/tests/unit/chat/test_credential_redaction.py` | 各凭证模式被掩码；普通文本（含 sk 前缀词）不误伤；私钥块整体掩码 |
| 媒体预算测试 | 小图全保留；超预算保留最新、插入省略提示；空列表不变 |

## 6. 风险评估与依赖

- **Anthropic 断点**：provider 对第 4 个断点之外的标记可能报 400——本实现最大 3 个；`cache_control` 仅在
  模型支持时添加，旧模型路径完全不变。网关不转发 `cache_control` 时行为退化为现状。
- **守卫拦截**：任何情况下都不放行未压缩的超预算上下文——拦截只替换为确定性 floor（仍需通过
  `post_compaction_validate`，失败再退机械截断）。floor 不调用 LLM，无新增成本。
- **running-work**：JobRegistry 读取失败一律返回空串；块内容只含 kind/label/status（无输出正文），
  长度硬上限 800 字符，不破坏"摘要必须更小"的整体语义。
- **视觉计价**：只解码前 64KB base64，内存有界；解析失败回退 1000（与现状一致）。
- **anchor 语义变化**：匹配从"回溯搜索末条指纹"收紧为"固定 base_count + 全前缀指纹"，不匹配时
  回退全量估算（正确性优先）；completion 计入会略微抬高预测值，属预期行为。需同步更新既有测试与
  调用点（2 处）。
- **凭证脱敏**：只做确定性掩码，不改变非敏感文本；脱敏发生在摘要落库前与 floor 生成时，
  不影响模型收到的原始用户输入。
- **双分支**：main 合并后 cherry-pick 到 release/win7；py38 扫描、架构棘轮 baseline 按分支实测
  （`wc -l` + 1 口径）。
- **并发会话**：主仓库有其他会话的未跟踪文件；本 worktree 操作一律使用绝对路径，避免 cwd 漂移。

## 7. 交付形态

- 分支：`feat/context-mgmt-p0-cache-fidelity`（基于 main `2024f54f4`）。
- 单个 PR（8 个任务分步提交），CI 绿后由用户 merge；随后 win7 cherry-pick PR。
- 计划文档在实施过程中勾选步骤；全部完成后按项目规则并入 `docs/technical/185` 并删除本计划文件。
