# 科研流水线 P2-5：流水线护照快照与断点续接

> 2026-12-08 · feat/pipeline-passport-resume
> 前序：P0-1 §190、P0-2 §191、P0-3 §192、P0-4 §193、P1-1 §194、P1-2 §195、
> P1-3 §197、P2-1 §198、P2-2 §199（评测基准）、P2-3 §200（可证伪性）、
> P2-4 §202（写作质量纪律）
> 调研来源：`/home/fz/project/academic/academic-research-skills/academic-pipeline/
> references/passport_as_reset_boundary.md`（ARS v3.6.3 权威协议，133 行）
>
> **编号说明**：本里程碑为 ARS 四大核心创新（10 阶段状态机 / Integrity Gate /
> 双轮审稿 + 修订教练 / **Material Passport 跨会话恢复**）中唯一未落的一项，
> 即 2026-12-04 对标优化计划「非目标（后续 PR）」清单中的
> `resume_from_passport`。本系列定为 **P2-5**。

---

## 背景与目标

ARS v3.6.3 的「Passport as Reset Boundary」协议解决的是：长会话在 FULL /
MANDATORY checkpoint 处把状态冻结为**护照快照 + 追加式边界账本**，新会话凭
`resume_from_passport=<hash>` 恢复，从而（a）跨会话/跨机器续接、（b）续接留下
可审计的追加式痕迹、（c）双续接被硬性拒绝。协议要点：

1. **边界账本（`reset_boundary[]`）追加只写不删**：`boundary` 条目在 checkpoint
   处追加，`resume` 条目在续接消费时追加并携带 `consumes_hash` 指针。
2. **哈希链**：新边界条目的 hash = 对「此前全部 boundary 条目（各自携带终态
   hash）+ 本条目（hash 字段用规范占位符 `"000000000000"`）」按规范字节流
   （canonical JSON，LF 分隔）做 SHA-256，取前 12 位十六进制。`resume` 条目不
   参与 hash 计算。
3. **awaiting_resume 纯账本可推**：boundary 条目 H「待续接」当且仅当账本中无
   更晚的 `resume` 条目满足 `consumes_hash == H`。
4. **哈希不匹配 = 硬错误**；双续接 = 硬错误；先提问用户、后持锁读-检-写，
   提问期间不持锁。
5. **并发**：ARS 用 POSIX `fcntl` 边车锁。sage 的等价物是 **SQLite 事务**
   （`_SQLITE_LOCK` + `BEGIN IMMEDIATE`，进程内互斥 + 跨进程文件锁），
   在「检查无既有 resume → 追加 resume」之间不释放事务，语义等价且无需
   `fcntl`（py38/Win7 兼容）。

sage 现状：流水线状态已由 SQLite 持久化（P0-1），阶段产物链已登记
（P0-3 护照绑定），checkpoint 为显式确认两态。缺的是**可移植快照 + 校验式
恢复 + 追加式审计账本**——这正是本里程碑。

### 目标

- **T1** 纯函数账本内核 `backend/research_pipeline/passport_ledger.py`：
  规范序列化、边界 hash 链计算/复验、`awaiting_resume` 推导、
  resume 追加与双续接拒绝。不读写文件与数据库。
- **T2** 快照与护照文件 `backend/research_pipeline/passport.py`：
  `build_pipeline_snapshot`（状态 + checkpoint 链 + 产物链 + 快照摘要）、
  `write_passport` / `load_passport`（含大小上限与结构校验）、
  产物文件核验（verified / stale / unverified 三态）。
- **T3** SQLite 账本仓储 `backend/research_pipeline/passport_store.py`：
  追加式表 `research_pipeline_reset_boundaries`（沿 `ensure_schema` 模式，
  不占迁移编号）；`append_boundary` 与事务内 `consume_boundary`（双续接
  检查与追加同一 `BEGIN IMMEDIATE` 事务）；内存实现供测试。
- **T4** 路由端点（`passport_router.py` 新模块，`router.py` 注册）：
  - `POST /{project_id}/passport/export` — 导出快照文件 + 追加 boundary 条目；
    响应含 `hash`、`reset_tag`（`[PASSPORT-RESET: ...]`）、文件路径。
  - `GET /{project_id}/passport/boundaries` — 账本列表 + 每条 `awaiting_resume`。
  - `POST /{project_id}/passport/resume` — 按 `hash`（本地默认导出目录定位）
    或 `passport_path`（外部文件）续接：校验文件内账本哈希链 → 校验快照摘要 →
    拒绝双续接 → 恢复流水线状态（目标为空库直接恢复；已有不同状态需
    `force=true`）→ 追加 resume 条目。产物文件核验为**提示性**（不阻塞）。
- **T5** 前端：`PassportPanel`（导出快照 / 账本列表 / 从快照续接对话框，
  显示待续接/已续接徽标与产物核验结论），装入 `ResearchWorkspace`。
- **T6** Electron IPC 三条命令 + `npm run ipc:manifest` 重生成 + api client。
<<<<<<< HEAD
- **T7** 技术文档 §207 + README 索引行；计划勾选回写。
=======
- **T7** 技术文档 §203 + README 索引行；计划勾选回写。
>>>>>>> origin/main

### 非目标

- 不做 ARS 的 `pending_decision` 分支选项（sage 的分支语义已由 checkpoint
  `user_decision` + 状态机 `advance` 显式校验承担；恢复只还原快照状态，
  之后推进必须走合法转换）。
- 不做 `stage=` 覆盖续接入口的任意跳阶段（同上，避免绕过状态机）。
- 不复制产物文件进护照（快照以路径 + sha256 引用产物；跨机时核验为 stale，
  提示用户另行搬运，符合 ARS `STALE/UNVERIFIED` 提示不阻塞语义）。
- 不新增评测基准 GATE_KIND（基准面是论文文本门禁；护照账本不适用）。
- 不做多项目账本合并（护照账本必须是目标账本的前缀或整体采纳，见风险 3）。

---

## 涉及文件

| 文件 | 变更 |
|---|---|
| `backend/research_pipeline/passport_ledger.py` | **新增** 账本纯函数内核 |
| `backend/research_pipeline/passport.py` | **新增** 快照构建 / 文件读写 / 产物核验 |
| `backend/research_pipeline/passport_store.py` | **新增** SQLite 追加式账本仓储 + 内存实现 |
| `backend/research_pipeline/passport_router.py` | **新增** 护照 3 端点与 DTO（架构行数守卫从 router.py 拆出） |
| `backend/research_pipeline/router.py` | 通过 `register_passport_endpoints` 注册护照端点 |
| `backend/main.py` | 注入 `reset_boundary_store_factory` |
| `backend/tests/unit/test_research_pipeline/test_passport_ledger.py` | **新增** 纯函数测试 |
| `backend/tests/unit/test_research_pipeline/test_passport_file.py` | **新增** 快照/文件/核验测试 |
| `backend/tests/unit/test_research_pipeline/test_passport_store.py` | **新增** 仓储测试 |
| `backend/tests/unit/test_research_pipeline/test_passport_router.py` | **新增** 端点测试 |
| `electron/commandRoutes/research_pipeline.ts` | +3 路由（export/boundaries/resume） |
| `electron/ipc-manifest.json` | `npm run ipc:manifest` 重生成 |
| `src/shared/api/researchPipelineApi.ts` | +3 方法与类型 |
| `src/features/research-workspace/types.ts` | +Passport 视图类型 |
| `src/features/research-workspace/researchWorkspaceStore.ts` | +导出/列表/续接动作 |
| `src/features/research-workspace/components/PassportPanel.tsx` | **新增** UI |
| `src/features/research-workspace/ResearchWorkspace.tsx` | 挂载 PassportPanel |
| `src/features/research-workspace/__tests__/PassportPanel.test.tsx` | **新增** 组件测试 |
<<<<<<< HEAD
| `docs/technical/207-research-pipeline-passport.md` | **新增** 技术章节（win7 编号 §207） |
| `docs/technical/README.md` | 索引行（§207） |
=======
| `docs/technical/203-research-pipeline-passport.md` | **新增** 技术章节 |
| `docs/technical/README.md` | 索引行（§203） |
>>>>>>> origin/main
| `docs/plans/2026-12-08_pipeline-passport-resume.md` | 本计划，实施中勾选 |

---

## 技术方案

### 1. 账本内核（纯函数）

条目形状（全部字段进入规范化序列化）：

```python
# boundary
{
  "kind": "boundary",
  "project_id": "p1",
  "stage": "writing",            # 快照时的当前阶段
  "next": "pre_integrity",       # 顺序下一阶段（FINALIZE → None，仅提示）
  "snapshot_digest": "<sha256>", # 快照规范序列化的摘要（防快照篡改）
  "generated_at": "2026-12-08T...",
  "session_marker": "<uuid4 hex>",
  "hash": "<12 hex>"             # 计算前占位 "000000000000"
}
# resume
{
  "kind": "resume",
  "project_id": "p1",
  "consumes_hash": "<12 hex>",
  "stage": "writing",            # resume 时恢复到的阶段（信息性）
  "generated_at": "...",
  "session_marker": "...",
  "user_note": None              # 可选备注
}
```

- 规范序列化：`json.dumps(entry, sort_keys=True, separators=(",", ":"),
  ensure_ascii=False).encode("utf-8")`。条目内只出现 str/int/bool/None/list/dict，
  **禁用 float**（避开 RFC 8785 数字规范化的实现差异；写入前断言）。
- `compute_boundary_hash(prior_boundaries, entry)`：prior 条目**逐个已含终态
  hash**，各自序列化后各补一个 `\n`；新条目以 `hash="000000000000"` 序列化并
  补 `\n`；拼接后 SHA-256，取 `hexdigest()[:12]`。
- `verify_ledger(entries)`：按序复验每条 boundary 的 hash；每条 resume 的
  `consumes_hash` 必须指向更早的 boundary 且全账本唯一；返回问题列表
  （index + reason），空列表即通过。
- `awaiting_resume(entries)`：单遍扫描，返回未被消费的 boundary hash 集合。
- `append_resume_entry(entries, boundary_hash, ...)`：boundary 不存在 →
  `LedgerError`；已消费 → `LedgerError`（双续接硬拒绝）；否则返回新账本。
- 摘要：`snapshot_digest = sha256(canonical_json(snapshot))`，快照内容只含
  JSON-safe 类型。

### 2. 快照与护照文件

快照（`build_pipeline_snapshot(state, artifacts)`）：`current_stage`、`status`、
`revision_round`、`checkpoints[]`（`to_dict`）、`artifacts[]`（`to_dict` 原样）、
`created_at`/`updated_at`。导出时在快照外层附加 `snapshot_digest`。

护照文件（JSON，UTF-8）：

```json
{
  "schema_version": "1",
  "kernel": "sage-pipeline-passport",
  "project_id": "p1",
  "generated_at": "...",
  "snapshot": {...},
  "reset_boundary": [<ledger entries>]
}
```

- 默认导出目录：`<sage.db 所在目录>/research_passports/<project_id>/`，
  文件名 `passport-<hash>.json`；也支持请求体显式 `output_dir`（绝对路径，
  `expanduser`，自动建目录）。
- `load_passport(path)`：文件不存在 → `PassportError`；大小 > 5 MB →
  拒绝；JSON 解析失败 / 结构校验失败 → 拒绝；随后 `verify_ledger` 必须通过
  （哈希链被篡改即硬错误）。
- `verify_snapshot_digest(passport, boundary_entry)`：重算快照摘要必须等于
  条目里的 `snapshot_digest`。
- `verify_artifacts(snapshot)`：逐个产物：有 path 且是目录 → 存在即过；
  是文件且有 sha256 → 哈希比对；是文件无 sha256 → 仅存在性；无 path →
  计入 unverified。返回 `{status: "verified"|"stale"|"unverified",
  checked, missing[], mismatched[], unverified[]}`；**仅提示不阻塞**。

### 3. SQLite 账本仓储

表（`ensure_schema` 幂等，沿 store.py/artifacts.py 模式）：

```sql
CREATE TABLE IF NOT EXISTS research_pipeline_reset_boundaries (
    project_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,            -- boundary | resume
    hash TEXT,                     -- boundary 才有
    consumes_hash TEXT,            -- resume 才有
    entry_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project_id, seq)
)
```

- `append_boundary(project_id, entry)`：读现有账本 → 计算 hash → 事务内
  `INSERT ... seq=max+1` 并返回终态条目。
- `consume_boundary(project_id, boundary_hash, resume_proto)`：**同一事务内**
  读账本 → `verify_ledger` → 查该 hash 是否已被 resume 消费（有则抛
  `LedgerError("boundary 已被续接")`）→ 追加 resume 条目。等价于 ARS 的
  read-check-append 加边车锁。
- 账本维护在 sage 侧「本地权威」；护照文件里的账本是导出时冻结的副本。
  续接时：
  - 本地账本为空 → **整体采纳**文件账本（已验证哈希链），再追加 resume；
  - 本地账本非空 → 文件账本必须是本地账本的**前缀**（逐条 kind/hash/
    consumes_hash 相等），否则 409「护照账本与本地账本不一致」。
  - 采纳/前缀确认后，双续接检查以合并后的账本为准。

### 4. 端点

- `POST /{project_id}/passport/export`（body：`export_dir?: str`）→
  `{hash, path, stage, next_stage, reset_tag, generated_at, artifact_count}`。
- `GET /{project_id}/passport/boundaries` → `{entries: [...每行
  seq/kind/hash/consumes_hash/stage/next/generated_at/awaiting_resume]}`
  （resume 行同样列出，构成完整审计轨迹）。
- `POST /{project_id}/passport/resume`（body：`hash?: str`、
  `passport_path?: str`、`force?: bool`、`note?: str`；`hash` 与
  `passport_path` 二选一）：
  1. 载入护照（`passport_path` 或默认目录 `passport-<hash>.json`；文件缺失 → 404）。
  2. 文件 project_id 与路径 project_id 不一致 → 400。
  3. 账本哈希链复验失败 → 400（硬错误）。
  4. 目标账本对齐（空库采纳 / 前缀校验），双续接 → 409。
  5. 快照摘要与 boundary 条目不一致 → 400。
  6. 状态恢复：目标无状态 → 保存快照状态；目标有状态且与快照完全一致
     （stage/status/revision_round/checkpoint ids+status 一致）→ 幂等恢复；
     否则 `force=true` 才覆盖，缺 force → 409（detail 说明当前 vs 快照阶段）。
  7. 追加 resume 条目（含恢复阶段与备注）。
  8. 返回 `{hash, restored_stage, previous_stage, verification, ledger_seq}`，
     `verification` 为产物核验结论（advisory）。
- 项目未初始化 → 404，与既有端点一致（续接前项目须经 `/init` 建立；
  空库场景 = 状态行不存在但项目已 init 的情形不成立——实际为空库时
  resume 端点允许项目缺失？**否**：先 409 提示先 init。保持与既有端点一致，
  一律 `_require_state`，但 resume 对「状态缺失」的处理见步骤 6——因此
  resume **不**调用 `_require_state`，而是 get 后按步骤 6 分支；项目缺失时
  恢复成功即完成 init 语义，避免用户在空库无法续接）。

### 5. 前端

`PassportPanel`（折叠面板，置于 `ResearchWorkspace` 主体顶部或阶段工具区）：

- 「导出快照」按钮 → 行内显示 hash + 路径；
- 账本列表：`hash`（mono 12 位）、`stage → next`、时间、`待续接`/`已续接` 徽标；
- 「从快照续接」：输入 `passport_path`（或选择待续接条目 → 用本地 hash 定位）
  + 可选「覆盖本地状态」勾选 + 备注 → 调 resume；响应中的产物核验结论
  （missing/mismatched 列表）行内展示；
- 错误经 store error 呈现。
- store 增加 `exportPassport` / `refreshBoundaries` / `resumeFromPassport`。

### 6. py38 / win7 兼容

- `typing.Dict/List/Optional/Tuple`，禁 PEP 585/604；`dataclass(frozen=True)` 可用；
- `datetime.now(timezone.utc)` + `noqa: UP017`；
- 不使用 `fcntl`/`match`/`str.removeprefix`；
- JSON `sort_keys` 确定性在 3.8/3.10 一致（条目禁 float）。

---

## 实施步骤

- [x] T1 账本内核 `passport_ledger.py` + 单测（hash 确定性/重排敏感/占位符规约/
      resume 不参与 hash/awaiting_resume/双续接拒绝/篡改发现）
- [x] T2 快照与护照文件 `passport.py` + 单测（摘要稳定/文件往返/大小上限/
      结构校验/产物三态核验）
- [x] T3 SQLite 账本仓储 `passport_store.py` + 单测（追加顺序/幂等 schema/
      事务内消费拒绝/内存实现同构）
- [x] T4 路由 3 端点 + 单测（导出→文件+账本、边界列表、续接空库恢复/
      幂等/force 回滚/双续接 409/哈希不匹配 400/账本篡改 400/前缀不一致 409/
      产物 stale 仅提示）
- [x] T5 前端 PassportPanel + store 动作 + 组件测试
- [x] T6 Electron 3 条 IPC + `npm run ipc:manifest` + api client；ipc-contract 绿
      （清单 512 条，前端契约 7/7 绿、后端契约 T2 绿）
- [x] T7 技术文档 §203 + README 索引 + 计划勾选；全量本地验证
      （ruff 干净 / 护照 4 文件 74 绿 / 工作区 vitest 10 文件 70 绿 / tsc 干净 /
      py38 编译 + 纯函数 44 绿 / prettier + eslint 干净 / ipc-contract 7+1 绿）
<<<<<<< HEAD
- [ ] T8 PR → CI 绿 → 用户确认合并 → cherry-pick win7（§ 重编号、py38 验证）→
      win7 PR → 用户确认合并 → 清理 → 记忆更新
=======
- [x] T8 PR #3608 → CI 绿 → 合并（`dbf913d8`）→ cherry-pick win7（§207 重编号、
      py38 验证）→ win7 PR #3609 → CI 绿 → 合并（`2ae1c7e02`）→ 清理 → 记忆更新
      （2026-12-08）
>>>>>>> origin/main

---

## 风险评估与依赖

1. **哈希跨实现一致性**：条目禁 float、固定 `sort_keys`+紧凑分隔符+`ensure_ascii=False`，
   并在测试中用**固定 fixture 断言已知 hash 值**（防未来重构漂移）。风险中。
2. **双续接竞态**：SQLite `BEGIN IMMEDIATE` 事务内「检查+追加」，跨进程由数据库
   文件锁保证；不依赖 `fcntl`。测试用仓储级顺序两连调覆盖。风险低。
3. **账本合并语义**：只接受「本地空 → 整体采纳」与「文件是本地前缀」两种形态，
   其余 409。不做任意合并（无法保证 hash 链连续性）。风险低。
4. **恢复覆盖风险**：无 `force` 时 409 且 detail 带 diff；前端默认不勾覆盖。
   风险低。
5. **产物跨机失效**：核验 stale 仅提示（ARS 语义），恢复的是状态而非文件。
   文档明确「护照不搬运产物文件」。风险低。
6. **文档编号竞争**：§203 可能被并发会话抢占，落笔时再次核对；
   win7 独立编号序列，cherry-pick 时按当时最小值顺延。
7. **依赖**：无新第三方依赖；复用 `_SQLITE_LOCK`/`Database`、`pipeline_state_machine`
   的 `next_sequential_stage`、既有 IPC 骨架。
