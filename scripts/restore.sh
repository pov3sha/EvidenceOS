#!/usr/bin/env bash
set -euo pipefail

ARCHIVE="${1:-}"
if [[ -z "$ARCHIVE" || ! -f "$ARCHIVE" ]]; then
  echo "Usage: $0 <path/to/evidence_os_backup.tar.gz> [target_db_name] [target_storage_dir]" >&2
  exit 1
fi

PG_CONTAINER="${PG_CONTAINER:-deploy-postgres-1}"
TARGET_DB="${2:-evidence_os_restore_test}"
TARGET_STORAGE="${3:-./data/uploads_restored}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

echo "==> Extracting $ARCHIVE"
tar -xzf "$ARCHIVE" -C "$TMP_DIR"
INNER_DIR="$(find "$TMP_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"

echo "==> Verifying SHA-256 manifest"
(cd "$INNER_DIR" && shasum -a 256 -c SHA256SUMS)

echo "==> Creating clean target database: $TARGET_DB"
docker exec "$PG_CONTAINER" psql -U "$POSTGRES_USER" -d postgres -c "DROP DATABASE IF EXISTS \"${TARGET_DB}\";"
docker exec "$PG_CONTAINER" psql -U "$POSTGRES_USER" -d postgres -c "CREATE DATABASE \"${TARGET_DB}\";"
docker exec "$PG_CONTAINER" psql -U "$POSTGRES_USER" -d "$TARGET_DB" -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_textsearch;"

echo "==> Restoring PostgreSQL dump into $TARGET_DB"
docker exec -i "$PG_CONTAINER" pg_restore -U "$POSTGRES_USER" -d "$TARGET_DB" --no-owner --exit-on-error < "${INNER_DIR}/database.dump"

echo "==> Restoring uploaded files into $TARGET_STORAGE"
rm -rf "$TARGET_STORAGE"
mkdir -p "$TARGET_STORAGE"
tar -xzf "${INNER_DIR}/uploads.tar.gz" -C "$TARGET_STORAGE"

echo "RESTORE_COMPLETE: db=$TARGET_DB storage=$TARGET_STORAGE"

