# 流水线护照：快照导出与断点续接（P2-5）

> 2026-12-08 新增。长会话在 checkpoint 处可能中断，而 sage 的流水线状态虽已由
> SQLite 持久化（P0-1）、阶段产物已登记（P0-3），但没有任何**可移植快照 +
> 校验式恢复 + 追加式审计账本**——换机器、换会话后无法确定「从哪个冻结点
> 接着跑」，也无法留痕证明续接发生过。
>
> 本里程碑把调研原文（`/home/fz/project/academic/academic-research-skills/
> academic-pipeline/references/passport_as_reset_boundary.md`，ARS v3.6.3
> 「Passport as Reset Boundary」协议）落到 sage：**护照文件（JSON 快照 +
> 冻结账本副本）+ 本地 SQLite 权威账本 + 哈希链校验 + 双续接拒绝**。
> 计划：`docs/plans/2026-12-08_pipeline-passport-resume.md`。

## 一、协议映射（ARS → sage）

| ARS 协议要素 | sage 实现 |
|---|---|
| `reset_boundary[]` 追加只写不删 | SQLite 表 `research_pipeline_reset_boundaries`（`ensure_schema` 幂等建表，不占迁移编号） |
| boundary 条目哈希链 | `compute_boundary_hash`：此前全部 boundary 条目（各含终态 hash）+ 本条目（hash 占位 `"000000000000"`）按 canonical JSON 逐条 LF 结尾拼接，sha256 取前 12 位小写十六进制 |
| resume 条目携带 `consumes_hash`，不参与哈希 | `append_resume_entry` 校验 boundary 存在且未被消费 |
| `awaiting_resume` 纯账本可推 | 单遍扫描：boundary 的 hash 未被任何更晚 resume 的 `consumes_hash` 指向即待续接 |
| 双续接硬拒绝 | 同一 `BEGIN IMMEDIATE` 事务内「检查已消费 → 追加 resume」，违反即 409 |
| POSIX `fcntl` 边车锁 | sage 等价物为 SQLite 事务（`_SQLITE_LOCK` 进程内互斥 + 数据库文件锁跨进程），py38/Win7 无兼容问题 |
| 护照文件可移植 | `passport-<hash>.json`：快照 + 冻结账本副本；产物按 `path`+`sha256` 引用**不复制文件** |

## 二、账本内核（`backend/research_pipeline/passport_ledger.py`，纯函数）

条目形状（全部字段进入规范化序列化，**禁 float**，`_reject_floats` 写入前断言）：

```python
# boundary
{"kind": "boundary", "project_id": "p1", "stage": "writing",
 "next": "pre_integrity", "snapshot_digest": "<64 hex>",
 "generated_at": "2026-12-08T08:00:00+00:00", "session_marker": "<uuid4 hex>",
 "hash": "<12 hex>"}
# resume
{"kind": "resume", "project_id": "p1", "consumes_hash": "<12 hex>",
 "stage": "writing", "generated_at": "...", "session_marker": "...",
 "user_note": None}
```

- `canonical_json_bytes`：`json.dumps(sort_keys=True, separators=(",", ":"),
  ensure_ascii=False)` 的 UTF-8 字节。哈希计算按 ARS 规约：prior 条目逐个
  序列化并各补 `\n`，新条目以占位 hash 序列化补 `\n`，拼接后 sha256 取
  `[:12]`。测试用**固定 fixture 断言已知 hash 值**，防未来重构漂移。
- `verify_ledger(entries)`：按序复验每条 boundary 的 hash、每条 resume 的
  `consumes_hash` 指向更早 boundary 且全账本唯一；返回问题列表
  （`index: reason` 字符串），空即通过。
- `awaiting_resume` / `find_boundary` / `is_boundary_consumed` 均为单遍扫描
  纯函数；`append_boundary_entry` / `append_resume_entry` 返回新账本
  （不原地修改，immutable 风格）。

## 三、快照与护照文件（`backend/research_pipeline/passport.py`）

`build_pipeline_snapshot(state, artifacts)` → `project_id / current_stage /
status / revision_round / checkpoints[] / artifacts[] / created_at /
updated_at`。`snapshot_digest = sha256(canonical_json(snapshot))`（64 hex），
导出时写入 boundary 条目，续接时复算比对，**快照被篡改即 400**。

护照文件结构：

```json
{
  "schema_version": "1",
  "kernel": "sage-pipeline-passport",
  "project_id": "p1",
  "generated_at": "2026-12-08T08:00:00+00:00",
  "snapshot": { "...": "见上" },
  "reset_boundary": [ "…冻结的账本条目副本…" ]
}
```

- `write_passport(passport, target_dir, boundary_hash)` 写
  `<target_dir>/passport-<hash>.json`（UTF-8, indent=2，自动建目录）。
- `load_passport(path)`：文件缺失 / **超 5 MB** / JSON 不可解析 / kernel 或
  schema 版本不符 / 快照缺字段 / `reset_boundary` 为空 / **账本哈希链
  校验失败** → `PassportError`（router 映射 400）。
- `safe_project_segment(project_id)`：将 project_id 清洗为安全单路径段
  （防 `..` / 分隔符注入），用于默认导出目录拼接。
- `verify_artifacts(snapshot)`（**建议性**，不阻塞）：逐个产物——
  无 path → `unverified`；path 不存在 → `missing`；目录按存在性通过；
  文件有 sha256 → 哈希比对（不符 → `mismatched`，读失败也按漂移处理，
  记 warning 不抛错）；文件无 sha256 → `unverified`。汇总三态：
  有 missing/mismatched → `stale`；否则有 unverified → `unverified`；
  否则 `verified`。返回 `{status, artifact_count, checked, unverified[],
  missing[], mismatched[]}`。

## 四、SQLite 账本仓储（`backend/research_pipeline/passport_store.py`）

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

- `ResetBoundaryRepository`（SQLite 权威）：
  - `append_boundary(project_id, fields)`：事务内读账本 → 计算 hash →
    `INSERT seq=max+1`，返回 `(终态条目, seq)`；
  - `consume(project_id, seed_entries, boundary_hash, resume_fields)`：
    **同一 `BEGIN IMMEDIATE` 事务**内——本地账本为空则逐条采纳 seed
    （逐条过 `merge_seed_entries` 校验，即「整体采纳」）；本地非空则
    文件账本必须是本地账本的 kind/hash/consumes_hash 逐条**前缀**，
    否则 `LedgerError`（409「账本不一致」）——然后执行消费检查并追加
    resume 条目。
  - 损坏行（`entry_json` 解析失败）在事务路径内抛 `LedgerError` 而不是
    静默跳过。
- `SqliteResetBoundaryStore`（应用层封装）与 `MemoryResetBoundaryStore`
  （测试/无持久化默认，router 缺省注入）同构。

## 五、REST 端点（`backend/research_pipeline/passport_router.py`，由 `router.py` 注册）

前缀 `/api/v1/research-pipeline`；`main.py` 通过
`reset_boundary_store_factory` + `passport_root_factory` 注入 SQLite 存储与
默认目录（`<数据库所在目录>/research_passports/<project_id>/`，未注入时回退
临时目录 + 内存存储）。

| 端点 | 语义 |
|---|---|
| `POST /{pid}/passport/export`（body `export_dir?` 绝对路径） | 要求状态已初始化（404）；追加 boundary 条目 → 冻结账本 → 写护照文件。响应 `{hash, path, stage, next_stage, reset_tag, generated_at, artifact_count}`；`reset_tag` 形如 `[PASSPORT-RESET: hash=…, stage=…, next=…]` |
| `GET /{pid}/passport/boundaries` | 账本全量列表（含 resume 行，构成完整审计轨迹），每行 `{seq, kind, hash, consumes_hash, stage, next, generated_at, awaiting_resume}` |
| `POST /{pid}/passport/resume`（body `hash?` / `passport_path?` 二选一，`force?`，`note?`） | 见下 |

resume 校验顺序（任一步失败即返回，不产生副作用）：

1. `hash` 与 `passport_path` 必须且只能提供一个（400）；非绝对路径 400；
2. 定位文件（hash → 默认目录 `passport-<hash>.json`）；缺失 404；
3. `load_passport`（大小/结构/**哈希链**校验失败 → 400）；
4. 文件 `project_id` 与目标项目不符 → 400；
5. `hash` 定位模式下取护照中「首个等待续接」的边界；无待续接边界 → 409；
6. 边界存在性（400）→ **快照摘要与边界条目比对**（不符 → 400）；
7. 快照还原为 `PipelineState`（结构非法 → 400）；
8. 状态一致性：目标无状态 → 直接恢复（完成 init 语义；resume **不**走
   `_require_state`）；目标有状态且与快照一致（stage/status/revision_round/
   checkpoint id+status 逐项相等）→ 幂等恢复；不一致且无 `force` → 409
   （detail 带当前 vs 快照阶段）；
9. 事务内消费边界（空库整体采纳文件账本；前缀不一致 / 双续接 → 409）→
   `store.save(restored)`。

响应 `{hash, restored_stage, previous_stage, ledger_seq, verification}`；
`verification` 为 §三 的建议性产物核验结论（stale/unverified 只提示）。

## 六、前端（`src/features/research-workspace`）

- **IPC**：`electron/commandRoutes/research_pipeline.ts` 新增 3 条 —
  `research_pipeline_passport_export` / `..._boundaries` / `..._resume`；
  清单 `electron/ipc-manifest.json` 经 `npm run ipc:manifest` 重生成（512 条）。
- **API client**：`researchPipelineApi.exportPassport / listBoundaries /
  resumePassport`；类型 `PassportExportView / PassportBoundaryView /
  ArtifactVerificationView / PassportResumeView`。
- **store**：`passportBoundaries / passportExporting / passportResuming /
  passportError / lastPassportExport / lastPassportResume` 七个状态字段 +
  `exportPassport / refreshBoundaries / resumeFromPassport` 三个动作；
  导出与续接成功后自动刷新账本，续接成功后刷新流水线状态并清空
  `viewingStage`；`openProject` / `closeWorkspace` 均重置护照字段。
- **`PassportPanel`**（挂在 `ResearchWorkspace` 主体顶部，折叠面板）：
  - **折叠时零请求**；展开时 `refreshBoundaries` 懒加载；
  - 头部徽标「N 条待续接」（`warning` 色）；
  - 「导出快照」→ 行内显示 hash + 路径 + `stage → next` + 产物数；
  - 账本列表：boundary 行显示 hash、`stage → next`、待续接（附「续接」
    按钮，按本地 hash 定位）/已续接徽标；resume 行显示 `consumes_hash`
    → 恢复阶段；每行时间戳；
  - 「从快照续接（外部护照文件）」：路径输入 + 备注 + 「覆盖本地状态」
    勾选（默认不勾）；
  - 续接结果行内展示恢复阶段与产物核验结论，missing/mismatched 列表
    `text-error` 提示（**advisory，永不禁用任何按钮**）。

## 七、测试与兼容性

- 后端 74 项单测（ledger 24 / passport 文件 20 / store 15 / router 15）+
  ipc 契约后端层；前端 `PassportPanel.test.tsx` 5 例（折叠零请求、徽标、
  导出、按路径续接 force+备注+核验展示、待续接条目按 hash 续接、
  空路径禁用）。
- py38 / Win7：`typing.Dict/List/Optional`（禁 PEP 585/604）、
  `datetime.now(timezone.utc)`（`noqa: UP017`）、无 `fcntl`/`match`；
  canonical JSON 的 `sort_keys` 确定性在 3.8/3.10 一致（条目禁 float）。

## 八、非目标与边界

- 不做 ARS `pending_decision` 分支选项（sage 由 checkpoint `user_decision`
  + 状态机 `advance` 显式校验承担；恢复只还原快照状态，推进仍走合法转换）。
- 不做 `stage=` 任意跳阶段续接入口。
- 不复制产物文件进护照：跨机续接时产物核验为 stale，提示用户另行搬运。
- 账本不合并任意差异：只接受「本地空 → 整体采纳」与「文件是本地前缀」，
  其余 409（无法保证跨合并的哈希链连续性）。
