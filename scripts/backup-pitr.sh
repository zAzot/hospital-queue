#!/usr/bin/env bash
# Базовий бекап Postgres + архів WAL для відновлення на момент часу (PITR). Файли шифруються (AES-256,
# ключ secrets/backup_passphrase). Робіть базовий бекап регулярно (наприклад, щодня): WAL між ними архівується
# автоматично (archive_mode=on), а точку відновлення можна обрати будь-яку після початку базового бекапу.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
ts=$(date +%Y%m%d-%H%M%S)
enc() { openssl enc -aes-256-cbc -pbkdf2 -salt -pass file:secrets/backup_passphrase -out "$1"; }

docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAt -c "SELECT pg_switch_wal()" >/dev/null'
docker compose exec -T postgres sh -c 'rm -rf /tmp/pgbase && pg_basebackup -U "$POSTGRES_USER" -D /tmp/pgbase -Ft -z -X fetch && tar -C /tmp/pgbase -cf - . && rm -rf /tmp/pgbase' \
  | enc "backups/base-$ts.tar.enc"
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAt -c "SELECT pg_switch_wal()" >/dev/null; sleep 2; tar -C /wal_archive -cf - .' \
  | enc "backups/wal-$ts.tar.enc"
echo "backups/base-$ts.tar.enc"
echo "backups/wal-$ts.tar.enc"
