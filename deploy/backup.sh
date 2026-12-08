#!/usr/bin/env bash
# Nightly Postgres dump. Keeps the last 14 days locally; copy them off the
# server too (e.g. uncomment the rclone line) since price history can't be rebuilt.
set -euo pipefail

cd "$(dirname "$0")"
# Read only what's needed; .env is Docker env-file syntax, not shell.
POSTGRES_USER=$(sed -n 's/^POSTGRES_USER=//p' .env)
POSTGRES_DB=$(sed -n 's/^POSTGRES_DB=//p' .env)

BACKUP_DIR="${BACKUP_DIR:-$(pwd)/backups}"
mkdir -p "$BACKUP_DIR"
file="$BACKUP_DIR/playables-$(date -u +%Y%m%d-%H%M%S).sql.gz"

docker compose exec -T db pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner | gzip > "$file"
echo "Wrote $file ($(du -h "$file" | cut -f1))"

# Prune local dumps older than 14 days.
find "$BACKUP_DIR" -maxdepth 1 -name 'playables-*.sql.gz' -mtime +14 -delete

# rclone copy "$file" remote:onepiece-playables-backups/
