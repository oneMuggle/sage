# GPU 策略分层：非 Win7 默认硬件加速 + Win7 保守软件路径 + 可切换开关

> 2026-12-23 新增（§246 后续路线第 1 项，参考 ZCode
> `desktopChromiumHardwareAccelerationEnabled` 默认开 + 启动最早期读盘）。
> main 见对应 PR；win7 同步 PR 同内容。实现入口 `electron/gpuPolicy.ts`。

## 一、背景与目标

此前 `electron/main.ts` 在所有平台无条件 `app.disableHardwareAcceleration()` +
`--disable-gpu`（Win7 另叠 `disable-gpu-compositing` / `disable-gpu-sandbox` /
`disable-dev-shm-usage` 与 `disable-features` 里的 `VizDisplayCompositor` /
`UseSkiaRenderer` / `Vulkan`）。这些 flag 是 Win7 老 GPU 驱动 / 缺补丁机器的
闪退缓解，但非 Win7 平台（Win10/11 / macOS / Linux）同样被迫走 CPU 软件合成
—— 是 §246 卡顿分析里的「最大放大器」。

目标：

1. **非 legacy 平台默认开启硬件加速**（Chromium 默认 GPU 路径）；
   **legacy Windows（NT major < 10，即 Win7/8）默认保持保守软件路径**（与历史
   行为逐字节一致，保启动稳定性）。
2. `SAGE_DISABLE_GPU=1` 强制软件路径（最高优先级）；`SAGE_ENABLE_GPU=1` 强制
   开启（供 Win7 真机试开）。
3. 设置页开关（`BasicTab` → `GpuAccelerationSection`）持久化偏好，下次启动生效。
4. packaged 下「上次 boot 实际启用 GPU + 上次异常退出（unclean）」→ 本次自动
   回落软件路径并持久化 `enabled:false`（reason 记自动回落），防 crash loop。
5. GPU 开启时过滤 compatProfile 里的软件路径降级 flag
   （`disable-gpu-compositing` / `disable-accelerated-2d-canvas`）。

## 二、决策规则（`resolveGpuDecision`）

按序：

| # | 条件 | 结果 | source |
|---|---|---|---|
| 1 | `SAGE_DISABLE_GPU` 为 `1`/`true` | 软件 | `env-disable` |
| 2 | `safeMode`（`SAGE_SAFE_MODE=1..3` 或 `compatProfile.level >= 1`） | 软件 | `safe-mode` |
| 3 | `SAGE_ENABLE_GPU` 为 `1`/`true` | 硬件加速 | `env-enable` |
| 4 | `preference = persisted.enabled ?? !legacyWindows`；`preference=false` | 软件 | `default`（legacy）/ `persisted` |
| 5 | `preference=true` 且 `isPackaged && previousRunUnclean && persisted.lastBoot.hardwareAcceleration === true` | 软件（`autoFailed=true`） | 同 4 |
| 6 | 否则 | 硬件加速 | `default` / `persisted` |

- 安全模式 / compat 档位 L1+ 强制走软件路径（与 L1 的 `disable-gpu-compositing`
  降级语义一致，避免在 GPU 开启平台被 `compatFlagsForGpu` 过滤成空转）；
  优先级高于 `SAGE_ENABLE_GPU` 与持久化偏好，仅低于 `SAGE_DISABLE_GPU`。
  3 次稳定启动后 compat 档位自愈降级、level 归 0 后 GPU 恢复。
- env 为显式覆盖：`SAGE_ENABLE_GPU=1` 不做 unclean 自动回落（用户自担）。
- unclean 判据来自 `last-run.json`（无 `clean_exit` 阶段即 unclean）。
- `autoFallback` 时 main 写回 `gpu-policy.json`：`enabled:false`、
  `reason='auto fallback after unclean boot'`；每次启动写 `lastBoot`。

## 三、Flag 方案（`buildGpuFlagPlan`）

只产出 GPU / 渲染相关项；`js-flags --max-old-space-size=2048`、
`force-webrtc-ip-handling-policy`、`disable-background-timer-throttling`、
`disable-backgrounding-occluded-windows`、`disable-renderer-backgrounding` 由
main.ts 照旧追加。

**软件路径（hardwareAcceleration=false，与历史逐字节一致）**：

- `app.disableHardwareAcceleration()`
- `[needsNoSandbox] no-sandbox`
- `disable-gpu`、`disable-software-rasterizer`、`in-process-gpu`
- `disable-features` = `VizDisplayCompositor,` +
  `Vulkan,UseSkiaRenderer,CalculateNativeWinOcclusion,UseChromeOSDirectVideoDecoder`
  （桌宠透明实验 `SAGE_PET_TRANSPARENCY_EXPERIMENT=1` 时去掉 `VizDisplayCompositor`）
- legacy Windows：`disable-gpu-compositing`（桌宠透明实验跳过）、
  `disable-gpu-sandbox`、`disable-dev-shm-usage`

**GPU 路径（hardwareAcceleration=true）**：

- `[needsNoSandbox] no-sandbox`（仅 legacy Windows 或 `SAGE_NO_SANDBOX=1`）
- `disable-features=CalculateNativeWinOcclusion`（arena token 窗口反节流必需）
- 不设 `disable-gpu` / `disable-software-rasterizer` / `in-process-gpu` /
  legacy 三项降级 / `VizDisplayCompositor` / `UseSkiaRenderer` 等

**compatProfile 联动**：`compatFlagsForGpu(effectiveFlags(profile), gpuEnabled)` 在
GPU 开启时过滤 `disable-gpu-compositing`、`disable-accelerated-2d-canvas`；其余
compat flag（`disable-site-isolation-trials`、`single-process`）保留。

## 四、持久化与 IPC

- 文件：`<userData>/diagnostics/gpu-policy.json`（原子写 tmp+rename；缺失/损坏 →
  默认；写失败 fail-open 仅告警）：

  ```json
  {
    "schema": 1,
    "enabled": null,
    "reason": "",
    "updatedAt": "2026-12-23T00:00:00.000Z",
    "lastBoot": { "hardwareAcceleration": true, "at": "2026-12-23T00:00:00.000Z" }
  }
  ```

  `enabled` 三态：`true` / `false` / `null`（= 平台默认）。
- IPC（`electron/gpuPolicyIpc.ts`，`isTrustedRenderer` 门控，直接 invoke 通道、
  不属 `sage:invoke` COMMAND_ROUTES）：
  - `gpu-policy:get-state` → `GpuPolicyState`（persistedEnabled / platformDefault /
    legacyWindows / envOverride / effectiveEnabled / bootHardwareAcceleration /
    bootSource / autoFallback / reason / restartRequired）
  - `gpu-policy:set-enabled { enabled: boolean | null }` → `GpuPolicyState`
  - `gpu-policy:relaunch` → `{ ok }`（app.relaunch + quit）
- preload：`window.electronAPI.gpuPolicy = { getState, setEnabled, relaunch }`；
  类型 `GpuPolicyElectronApiBridge` 在 `src/shared/types/electron-api.d.ts`（可选成员，
  web / 旧 preload 缺省）。

## 五、设置页

- `src/pages/settings/GpuAccelerationSection.tsx`（BasicTab「数据」区，`SettingRow
  anchor="gpuAcceleration"`）：
  - 开关写持久化偏好（`checked = persistedEnabled ?? platformDefault`；env 覆盖时
    显示实际生效值 `effectiveEnabled` 并锁定开关）；
  - 显示「当前启动：硬件加速已启用 / 软件渲染（硬件加速关闭）」；
  - `restartRequired` 时显示「更改将在下次启动生效」+「立即重启」；
  - `persistedEnabled !== null` 时显示「恢复平台默认」（setEnabled(null)）；
  - env 覆盖（`SAGE_ENABLE_GPU` / `SAGE_DISABLE_GPU`）锁定开关并提示；
  - 读取失败显示错误 + 「重试」；保存失败显示错误提示并保持原状态；
  - `autoFallback` 时显示自动回落说明；
  - 无 bridge 时整段隐藏（同 DataDirSection）。
- i18n：`settings.gpu.*`（`locales/zh/settingsGpu.ts` / `en/settingsGpu.ts`）。
- 搜索索引：`settingsSearchEntriesPerf.ts`（key `gpuAcceleration`，tab=basic）。

## 六、启动顺序（main.ts）

`DIAG_DIR` / `LAST_RUN_FILE` / `previousRun` / `previousKind` 上移到 GPU flag 之前
（GPU 决策需要上一次运行状态）；**compatProfile 读取/自愈/升档块也移到 GPU 决策
之前**（`SAFE_MODE_ACTIVE = forcedSafeModeActive || compatProfile.level >= 1` 传给
GPU 决策）；随后 `initGpuPolicyAtBoot`（读盘 → 决策 → 持久化 lastBoot/autoFallback）
→ `buildGpuFlagPlan` 应用 flags → 公共 switch →
`compatFlagsForGpu` 应用 compat flags。决策写入 `logger.info('main: gpu policy', ...)`。

## 七、测试与验证

- `electron/__tests__/gpuPolicy.test.ts`（决策矩阵 / flag 方案 / compat 过滤 /
  文件 IO / `initGpuPolicyAtBoot`）；`electron/__tests__/gpuPolicyIpc.test.ts`
  （信任门控 / get-state / set-enabled 校验与落盘 / relaunch / env 覆盖投影）。
- `src/pages/settings/__tests__/GpuAccelerationSection.test.tsx`（bridge 缺失隐藏 /
  渲染 / 切换写偏好 / 重启 / 恢复默认 / env 锁定 / 自动回落说明）。
- 架构基线：`electron/main.ts` 净减少（3966→3959）；`electron/preload.ts`
  1075→1085（+10，新 bridge，ratchet 协议单条上调）。
- 本地：electron 119 文件 / 1172 例、settings+i18n 95 文件 / 574 例、typecheck、
  typecheck:electron、lint（0 error）、architecture-check、font-scale 全过。

## 八、风险与回滚

- 非 Win7 默认改开 GPU：异常驱动由 Chromium 自动回退；`unclean` 自动回落 +
  持久化禁用；`SAGE_DISABLE_GPU=1` 立即逃生；设置页可关；整体回滚即 revert。
- Win7 默认不变（软件路径逐字节一致）；真机试开用 `SAGE_ENABLE_GPU=1` 或设置页
  开关（下次启动生效），异常时自动回落或关闭开关。
- unclean 误判（非 GPU 原因崩溃）：仅影响「本次 + 持久化禁用」，设置页可一键恢复；
  dev / 非 packaged 不触发自动回落。
