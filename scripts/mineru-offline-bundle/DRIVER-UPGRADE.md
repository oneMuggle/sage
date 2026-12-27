# NVIDIA 驱动离线升级（RTX A6000）

MinerU 离线包**自带** CUDA 12.8 运行时（`nvidia-*_cu12` wheel），目标机无需安装
CUDA Toolkit；决定能否启动的是**内核驱动版本**。

本文用于兜底：先按 [README.md](README.md) 直接装离线包；若 vLLM 因驱动过旧启动失败，
再用本包里的 `.run` 把驱动升级上去。

| 项 | 值 |
|---|---|
| 驱动版本 | **580.196.07**（580 LTSB，CUDA 13.0 驱动线） |
| 适用 GPU | NVIDIA RTX A6000（Ampere, CC 8.6；PCI ID `10DE:2230`，已在官方 README 支持列表核验） |
| 安装包 | `NVIDIA-Linux-x86_64-580.196.07.run`（≈379 MiB，自解压） |
| 内核 | Linux **4.15 及以上**（官方 README 第 2 章原文：`Linux kernel 4.15 and newer`） |
| 参考 | 同目录 `README-580.196.07.txt`（NVIDIA 官方驱动 README 全文） |
| 兼容性 | 新驱动可运行旧 CUDA 应用：580 驱动完全覆盖离线包的 CUDA 12.8 运行时 |

> **为什么是 580 而不是 570**：570 分支（末版 570.211.01）是 Production Branch，
> 已于 2026-01-27 EOL，不再有安全修复。580 是当前 LTSB（支持到 2028 年），
> 同样满足「驱动 ≥ 570」的 cu128 门槛，且为后续 CUDA 13 栈留有余量。

---

## 0. 什么时候需要升级

先正常装离线包（`install.sh` + `verify.sh`），启动后看日志：

```bash
journalctl -u mineru -n 200 --no-pager | grep -iE 'cuda|ptx|driver|toolchain'
```

出现以下任一现象，说明驱动版本不够：

| 日志/报错 | 含义 |
|---|---|
| `the provided PTX was compiled with an unsupported toolchain` | vLLM 的预编译 PTX 比驱动新 |
| `cudaErrorCallRequiresNewerDriver` / `CUDA driver version is insufficient` | 驱动低于运行时要求 |
| `nvidia-smi` 显示 `CUDA Version: 12.4` 且 vLLM 初始化失败 | 驱动为 550.x，处于兼容性临界 |

若服务已能正常解析文档，**不需要**升级驱动。

---

## 1. 目标机前置检查

```bash
# 当前驱动与 GPU
nvidia-smi --query-gpu=name,driver_version --format=csv,noheader

# 内核与编译环境（.run 需要现场编译内核模块）
uname -r
command -v gcc make dkms || true
ls -d /usr/src/kernels/"$(uname -r)" /usr/src/linux-headers-"$(uname -r)" 2>/dev/null || true

# Secure Boot（开启的话需 MOK 签名，内网服务器通常已关闭）
mokutil --sb-state 2>/dev/null || echo '无 mokutil，按已关闭处理'
```

安装编译依赖（**离线机需先配好本地 ISO/镜像源**）：

```bash
# RHEL / Rocky / Alma / openEuler
sudo dnf install -y gcc make dkms elfutils-libelf-devel "kernel-devel-$(uname -r)"

# Ubuntu / Debian
sudo apt-get install -y gcc make dkms "linux-headers-$(uname -r)"
```

> 内核要求：580 分支需要 Linux 内核 ≥ 4.15（官方 README「Minimum Requirements」：
> `Linux kernel 4.15 and newer`；对应 Ubuntu 18.04+ / RHEL 8+ 量级）。
> CentOS 7（3.10 内核）**不支持**，只能升级系统，或在旧驱动上改走
> `VLM_ENGINE=transformers` 的离线包（不依赖 vLLM）。

---

## 2. 安装

```bash
# 1) 校验安装包
sha256sum -c NVIDIA-Linux-x86_64-580.196.07.run.sha256sum
chmod +x NVIDIA-Linux-x86_64-580.196.07.run

# 2) 停掉占用 GPU 的服务
sudo systemctl stop mineru 2>/dev/null || true

# 3) 卸载发行版自带驱动（若旧驱动是 dnf/apt 装的，避免与 .run 冲突）
#    RHEL 系：sudo dnf remove -y 'nvidia-*'
#    Ubuntu 系：sudo apt-get purge -y 'nvidia-*'

# 4) 关闭图形会话（无桌面的服务器可跳过）
sudo systemctl isolate multi-user.target

# 5) 静默安装并注册 DKMS（内核升级后自动重编模块）
sudo ./NVIDIA-Linux-x86_64-580.196.07.run --silent --dkms
```

- 想保留交互界面（会询问 nouveau 处理、32 位兼容库等）：去掉 `--silent` 直接执行。
- 无 `dkms` 时去掉 `--dkms`，代价是内核升级后需重跑安装器。
- 安装器日志：`/var/log/nvidia-installer.log`。

```bash
# 6) 重启（旧内核模块仍被占用时 nvidia-smi 不会更新）
sudo reboot
```

---

## 3. 验证

```bash
nvidia-smi
# 期望：Driver Version: 580.196.07   CUDA Version: 13.0
nvidia-smi --query-gpu=name,driver_version,memory.total --format=csv

# 确认模块已加载且无 nouveau 冲突
lsmod | grep -E '^nvidia'
```

驱动就绪后重新启动 MinerU 并验收：

```bash
sudo systemctl start mineru
sudo ./verify.sh
```

---

## 4. 回滚

```bash
# 卸载 580
sudo ./NVIDIA-Linux-x86_64-580.196.07.run --uninstall

# 恢复旧驱动（二选一）
sudo dnf install -y nvidia-driver-<旧版本>        # 或 apt-get install
# 或用旧版 .run 重装（升级前建议先备份当前版本的 .run）
```

> 卸载后如 `nvidia-smi` 报找不到设备，重启一次即可。

---

## 5. 常见问题

| 现象 | 处理 |
|---|---|
| 安装器报 `Unable to find the kernel source tree` | 缺 `kernel-devel-$(uname -r)` / `linux-headers-$(uname -r)`，装好后重跑 |
| 报 `ERROR: An NVIDIA kernel module ... already loaded` | 先 `sudo systemctl isolate multi-user.target`（或重启到文本模式）再装 |
| 重启后 `nvidia-smi` 仍显示旧版本 | 旧模块未卸载：确认已 reboot，且没有 nouveau 抢占 |
| Secure Boot 导致模块拒载 | `mokutil --sb-state` 确认；需注册 MOK 或关闭 Secure Boot |
| 安装后 X 起不来 | 无桌面服务器可忽略；有桌面时用 `--no-opengl-files` 重装 |
| 想恢复发行版包管理 | `--uninstall` 后用 dnf/apt 重装对应版本 |
