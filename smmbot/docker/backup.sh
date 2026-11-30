#!/bin/sh
# Daily pg_dump backup loop. Keeps the newest $BACKUP_KEEP dumps (default 7).
set -eu
KEEP="${BACKUP_KEEP:-7}"
DIR=/backups
mkdir -p "$DIR"

prune_old() {
  # list newest first, skip the first $KEEP, delete the rest (only our own dump files)
  ls -1t "$DIR"/smmbot-*.sql.gz 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do
    case "$old" in
      "$DIR"/smmbot-*.sql.gz) rm -f -- "$old" ;;
    esac
  done
}

run_backup() {
  ts=$(date -u +%Y%m%d-%H%M%S)
  file="$DIR/smmbot-$ts.sql.gz"
  echo "[backup] dumping to $file"
  if pg_dump -h postgres -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --clean --if-exists | gzip > "$file.partial"; then
    mv -- "$file.partial" "$file"
    echo "[backup] done"
  else
    mv -- "$file.partial" "$DIR/failed-$ts.partial" 2>/dev/null || true
    echo "[backup] FAILED" >&2
  fi
  prune_old
}

if [ "${1:-}" = "once" ]; then
  run_backup
  exit 0
fi

while true; do
  run_backup
  sleep 86400
done
