#!/usr/bin/env bash
# Sage Console 源码环境启动器（Linux/macOS）。
# 要求后端使用 sage-backend conda 环境；可通过 SAGE_PYTHON 指定解释器。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# worktree 端口隔离：存在 .env.local 时加载 PYTHON_BACKEND_PORT / VITE_DEV_PORT
if [[ -f .env.local ]]; then
  set -a
  # shellcheck disable=SC1091
  source .env.local
  set +a
fi

exec "${SAGE_PYTHON:-python}" -m backend.cli.console "$@"
