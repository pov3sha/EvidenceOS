#!/usr/bin/env bash
set -euo pipefail

BACKUP_DIR="${BACKUP_DIR:-./backups}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="${BACKUP_DIR}/evidence_os_${TS}"
PG_CONTAINER="${PG_CONTAINER:-deploy-postgres-1}"
POSTGRES_DB="${POSTGRES_DB:-evidence_os}"
POSTGRES_USER="${POSTGRES_USER:-postgres}"
STORAGE_DIR="${STORAGE_DIR:-./data/uploads}"

mkdir -p "$OUT_DIR"

echo "==> Dumping PostgreSQL database ($POSTGRES_DB) from container $PG_CONTAINER"
docker exec "$PG_CONTAINER" pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom --no-owner > "${OUT_DIR}/database.dump"

echo "==> Archiving uploaded files ($STORAGE_DIR)"
mkdir -p "$STORAGE_DIR"
tar -czf "${OUT_DIR}/uploads.tar.gz" -C "$STORAGE_DIR" .

echo "==> Writing SHA-256 manifest"
(cd "$OUT_DIR" && shasum -a 256 database.dump uploads.tar.gz > SHA256SUMS)

ARCHIVE="${BACKUP_DIR}/evidence_os_${TS}.tar.gz"
tar -czf "$ARCHIVE" -C "$BACKUP_DIR" "evidence_os_${TS}"
rm -rf "$OUT_DIR"

echo "BACKUP_COMPLETE: $ARCHIVE"

