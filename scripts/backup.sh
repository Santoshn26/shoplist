#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
BACKUP_DIR="${BACKUP_DIR:-${PROJECT_DIR}/backups}"
CONTAINER="${CONTAINER_NAME:-shoplist}"
KEEP_DAYS="${KEEP_DAYS:-14}"
STAMP="$(date +%Y%m%d-%H%M%S)"
OUT_FILE="${BACKUP_DIR}/shoplist-${STAMP}.db.gz"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

# Safe online SQLite backup via Python sqlite3.Connection.backup() (WAL-safe)
docker exec "${CONTAINER}" python3 -c "
import gzip, os, shutil, sqlite3, tempfile
src_path = os.environ.get('DB_PATH', '/data/shoplist.db')
fd, tmp_path = tempfile.mkstemp(suffix='.db')
os.close(fd)
try:
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(tmp_path)
    src.backup(dst)
    dst.close()
    src.close()
    with open(tmp_path, 'rb') as f_in, gzip.open('/tmp/shoplist_backup.db.gz', 'wb') as f_out:
        shutil.copyfileobj(f_in, f_out)
finally:
    if os.path.exists(tmp_path):
        os.remove(tmp_path)
"

docker cp "${CONTAINER}:/tmp/shoplist_backup.db.gz" "${OUT_FILE}"
docker exec "${CONTAINER}" rm -f /tmp/shoplist_backup.db.gz
chmod 600 "${OUT_FILE}"

# Rotate backups older than KEEP_DAYS
find "${BACKUP_DIR}" -name 'shoplist-*.db.gz' -type f -mtime +"${KEEP_DAYS}" -delete

echo "Backup saved: ${OUT_FILE} ($(du -h "${OUT_FILE}" | cut -f1))"
