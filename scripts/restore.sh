#!/usr/bin/env bash
# Відновлення з бекапу: scripts/restore.sh backups/hospital-YYYYMMDD-HHMMSS.dump.enc
# УВАГА: існуючі таблиці будуть замінені. Після відновлення виконайте:
#   docker compose exec app python -m hospital.cli reconcile --fix
set -euo pipefail
cd "$(dirname "$0")/.."
file="${1:?usage: restore.sh <backup.dump.enc>}"
if [ "${CONFIRM:-}" != "yes" ]; then
  read -r -p "Replace current database contents with $file? [y/N] " answer
  [ "${answer%$'\r'}" = "y" ] || { echo "aborted"; exit 1; }
fi
openssl enc -d -aes-256-cbc -pbkdf2 -pass file:secrets/backup_passphrase -in "$file" \
  | docker compose exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --single-transaction'
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qAt -c "REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM app"' >/dev/null
echo "restored (audit_log privileges re-applied); now run: docker compose exec app python -m hospital.cli reconcile --fix"
