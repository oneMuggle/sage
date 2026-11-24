#!/usr/bin/env bash
# =============================================================================
# NVIDIA 驱动离线包 — 联网机下载脚本
#
# 产出（默认 $HOME/mineru-offline-bundle-out/driver/）：
#   NVIDIA-Linux-x86_64-<ver>.run
#   NVIDIA-Linux-x86_64-<ver>.run.sha256sum   （NVIDIA 官方校验值）
#   DRIVER-UPGRADE.md                          （目标机安装/回滚说明）
#
# 用法：
#   bash scripts/mineru-offline-bundle/fetch-driver.sh
#   DRV_VERSION=570.211.01 OUT_DIR=/data/mineru-driver \
#     bash scripts/mineru-offline-bundle/fetch-driver.sh
#
# 版本说明：
#   580（默认 580.196.07）是当前 LTSB，CUDA 13.0 驱动线，兼容 cu128 离线包；
#   570（末版 570.211.01）已 EOL，仅在与旧环境严格对齐时使用。
# =============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRV_VERSION="${DRV_VERSION:-580.196.07}"
OUT_DIR="${OUT_DIR:-$HOME/mineru-offline-bundle-out/driver}"
BASE="https://download.nvidia.com/XFree86/Linux-x86_64/${DRV_VERSION}"
FILE="NVIDIA-Linux-x86_64-${DRV_VERSION}.run"

log() { printf '\033[1;32m[driver]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[driver:error]\033[0m %s\n' "$*" >&2; exit 1; }

command -v curl >/dev/null 2>&1 || die "缺少 curl"
command -v sha256sum >/dev/null 2>&1 || die "缺少 sha256sum"

mkdir -p "$OUT_DIR"

log "获取官方校验值（$DRV_VERSION）"
curl -fsSL --retry 3 --max-time 120 \
  -o "$OUT_DIR/$FILE.sha256sum" "$BASE/$FILE.sha256sum" \
  || die "无法获取 $FILE.sha256sum（版本号是否有效？）"

if [ -s "$OUT_DIR/$FILE" ] \
   && ( cd "$OUT_DIR" && sha256sum -c "$FILE.sha256sum" >/dev/null 2>&1 ); then
  log "已存在且校验通过，跳过下载"
else
  log "下载 $FILE（约 380 MB，支持断点续传）"
  resume=()
  [ -s "$OUT_DIR/$FILE.part" ] && resume=(-C -)
  curl -fL --retry 5 --retry-delay 5 "${resume[@]}" --connect-timeout 20 \
    -o "$OUT_DIR/$FILE.part" "$BASE/$FILE" \
    || die "下载中断；重跑本脚本会从 .part 续传"
  mv "$OUT_DIR/$FILE.part" "$OUT_DIR/$FILE"

  log "校验 SHA256"
  ( cd "$OUT_DIR" && sha256sum -c "$FILE.sha256sum" ) \
    || die "校验失败，删除 $OUT_DIR/$FILE 后重跑"
fi

cp "$SCRIPT_DIR/DRIVER-UPGRADE.md" "$OUT_DIR/"

log "完成：$OUT_DIR"
ls -lh "$OUT_DIR/$FILE" "$OUT_DIR/$FILE.sha256sum" "$OUT_DIR/DRIVER-UPGRADE.md"
