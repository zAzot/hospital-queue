#!/usr/bin/env bash
# Автоматична перевірка відновлення на момент часу на працюючому стеку:
# створює дані до і після контрольної точки, робить бекап, відновлює на контрольну точку й звіряє результат.
set -euo pipefail
cd "$(dirname "$0")/.."
export MSYS_NO_PATHCONV=1
psqlc() { docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAt -c "$0"' "$1"; }

psqlc "CREATE TABLE IF NOT EXISTS pitr_probe(id serial primary key, label text, at timestamptz default now())" >/dev/null
psqlc "INSERT INTO pitr_probe(label) VALUES ('before-backup')" >/dev/null
out=$(bash scripts/backup-pitr.sh); base=$(echo "$out" | sed -n 1p); wal=$(echo "$out" | sed -n 2p)
psqlc "INSERT INTO pitr_probe(label) VALUES ('after-backup-before-target')" >/dev/null
sleep 2
target=$(psqlc "SELECT to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') || '+00'")
sleep 2
psqlc "INSERT INTO pitr_probe(label) VALUES ('after-target')" >/dev/null
psqlc "SELECT pg_switch_wal()" >/dev/null
# свіжий архів WAL, що містить усі три вставки
wal2="backups/wal-drill-$(date +%s).tar.enc"
docker compose exec -T postgres sh -c 'sleep 2; tar -C /wal_archive -cf - .' \
  | openssl enc -aes-256-cbc -pbkdf2 -salt -pass file:secrets/backup_passphrase -out "$wal2"

bash scripts/restore-pitr.sh "$base" "$wal2" "$target" hospital-pitr-drill
rows=$(docker exec hospital-pitr-check psql -U hospital -d hospital -qAt -c "SELECT string_agg(label, ',' ORDER BY id) FROM pitr_probe")
echo "restored rows: $rows"
docker rm -f hospital-pitr-check >/dev/null; docker volume rm hospital-pitr-drill >/dev/null
psqlc "DROP TABLE pitr_probe" >/dev/null
if [ "$rows" = "before-backup,after-backup-before-target" ]; then echo "PITR DRILL OK"; else echo "PITR DRILL FAILED"; exit 1; fi
