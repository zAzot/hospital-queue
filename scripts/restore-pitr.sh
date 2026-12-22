#!/usr/bin/env bash
# Відновлення Postgres на момент часу в ОКРЕМИЙ контейнер (бойова БД не змінюється): перевірка або підготовка до заміни.
#   scripts/restore-pitr.sh backups/base-*.tar.enc backups/wal-*.tar.enc "2026-11-28 10:30:00+00" [ім'я-тому]
# Результат: контейнер hospital-pitr-check з відновленою БД (psql: docker exec -it hospital-pitr-check psql -U hospital hospital).
# Видалити: docker rm -f hospital-pitr-check && docker volume rm <ім'я-тому>
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
base="${1:?base backup}"; wal="${2:?wal archive}"; target="${3:?recovery target time}"; vol="${4:-hospital-pitr}"
image="postgres:16.6-alpine"
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
dec() { openssl enc -d -aes-256-cbc -pbkdf2 -pass file:secrets/backup_passphrase -in "$1"; }

mkdir -p "$tmp/base" "$tmp/wal"
dec "$base" | tar -C "$tmp/base" -xf -
dec "$wal" | tar -C "$tmp/wal" -xf -

docker rm -f hospital-pitr-check >/dev/null 2>&1 || true
docker volume rm -f "$vol" >/dev/null
docker volume create "$vol" >/dev/null
tmpdir_unix=$(cd "$tmp" && pwd -W 2>/dev/null || pwd)
docker run --rm --user root -v "$vol:/restore" -v "$tmpdir_unix:/in:ro" -e TARGET="$target" "$image" sh -c '
  set -e
  mkdir -p /restore/data /restore/wal
  tar -xzf /in/base/base.tar.gz -C /restore/data
  cp -a /in/wal/. /restore/wal/
  # WAL, потрібний для узгодженості самого бекапу
  [ -f /in/base/pg_wal.tar.gz ] && mkdir -p /restore/data/pg_wal && tar -xzf /in/base/pg_wal.tar.gz -C /restore/data/pg_wal
  cat >> /restore/data/postgresql.auto.conf <<EOF
restore_command = '"'"'cp /restore/wal/%f %p'"'"'
recovery_target_time = '"'"'$TARGET'"'"'
recovery_target_action = '"'"'promote'"'"'
EOF
  touch /restore/data/recovery.signal
  chown -R 70:70 /restore && chmod 700 /restore/data
'
docker run -d --name hospital-pitr-check -v "$vol:/restore" -e PGDATA=/restore/data "$image" \
  postgres -c listen_addresses=localhost >/dev/null
for _ in $(seq 1 30); do
  if docker exec hospital-pitr-check psql -U hospital -d hospital -qAt -c "SELECT NOT pg_is_in_recovery()" 2>/dev/null | grep -q t; then
    echo "restored to ${target}; container hospital-pitr-check is running"; exit 0
  fi
  sleep 1
done
echo "recovery did not finish; logs:"; docker logs --tail 30 hospital-pitr-check; exit 1
