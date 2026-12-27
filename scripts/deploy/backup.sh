#!/usr/bin/env bash
# Sage 内网服务器备份脚本：一致性备份 SQLite 主库 + 用户数据目录，并按保留期清理。
#
# 用法：  sudo -u sage /opt/sage/scripts/deploy/backup.sh
# 定时：  建议装到 sage 用户 crontab（sudo crontab -u sage -e），示例见
#         docs/technical/231-server-deployment.md
# 环境变量（可按需覆盖）：
#   BACKUP_ROOT            备份根目录                默认 /var/backups/sage（需 sage 可写）
#   SAGE_USER_DATA_DIR     用户数据目录              默认 /var/lib/sage/data
#   SAGE_DB_PATH           SQLite 主库路径           默认 $SAGE_USER_DATA_DIR/sage.db
#   SAGE_PYTHON            Python 解释器             默认 python3
#   RETENTION_DAYS         备份保留天数              默认 14
set -euo pipefail
umask 077  # 备份含主库与用户数据：目录 700 / 文件 600，禁止同机其他账号读取

BACKUP_ROOT="${BACKUP_ROOT:-/var/backups/sage}"
SAGE_USER_DATA_DIR="${SAGE_USER_DATA_DIR:-/var/lib/sage/data}"
SAGE_DB_PATH="${SAGE_DB_PATH:-${SAGE_USER_DATA_DIR}/sage.db}"
SAGE_PYTHON="${SAGE_PYTHON:-python3}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="${BACKUP_ROOT}/${STAMP}"
DEST_TMP="${BACKUP_ROOT}/.${STAMP}.tmp"
mkdir -p "${DEST_TMP}"
cleanup() {
  if [[ -d "${DEST_TMP}" ]]; then rm -rf -- "${DEST_TMP}"; fi
}
trap cleanup EXIT

# 1) SQLite 一致性备份（sqlite3 backup API 可安全处理 WAL 中的在途写入）
if [[ -f "${SAGE_DB_PATH}" ]]; then
  "${SAGE_PYTHON}" - "${SAGE_DB_PATH}" "${DEST_TMP}/sage.db" <<'PY'
import sqlite3
import sys

src_path, dst_path = sys.argv[1], sys.argv[2]
with sqlite3.connect(src_path) as src, sqlite3.connect(dst_path) as dst:
    src.backup(dst)
PY
  echo "[backup] sqlite -> ${DEST}/sage.db"
else
  echo "[backup] 跳过 SQLite：${SAGE_DB_PATH} 不存在" >&2
fi

# 2) 用户数据目录打包（排除主库及其 WAL/SHM，主库已单独一致性备份）
if [[ -d "${SAGE_USER_DATA_DIR}" ]]; then
  parent_dir="$(dirname "${SAGE_USER_DATA_DIR}")"
  base_name="$(basename "${SAGE_USER_DATA_DIR}")"
  db_rel=""
  case "${SAGE_DB_PATH}" in
    "${SAGE_USER_DATA_DIR}/"*) db_rel="${SAGE_DB_PATH#"${SAGE_USER_DATA_DIR}/"}" ;;
  esac
  exclude_args=()
  if [[ -n "${db_rel}" ]]; then
    exclude_args+=(
      "--exclude=${base_name}/${db_rel}"
      "--exclude=${base_name}/${db_rel}-wal"
      "--exclude=${base_name}/${db_rel}-shm"
    )
  fi
  tar -C "${parent_dir}" ${exclude_args[@]+"${exclude_args[@]}"} \
    -czf "${DEST_TMP}/user-data.tar.gz" "${base_name}"
  echo "[backup] user-data -> ${DEST}/user-data.tar.gz"
else
  echo "[backup] 跳过用户数据目录：${SAGE_USER_DATA_DIR} 不存在" >&2
fi

# 两段都成功后原子切换为正式目录（失败时 trap 清理半成品）
mv "${DEST_TMP}" "${DEST}"
trap - EXIT

# 3) 清理超过保留期的历史备份
if [[ -d "${BACKUP_ROOT}" ]]; then
  find "${BACKUP_ROOT}" -mindepth 1 -maxdepth 1 -type d \
    -mtime +"${RETENTION_DAYS}" -exec rm -rf -- {} +
fi

echo "[backup] done -> ${DEST} (保留 ${RETENTION_DAYS} 天)"
