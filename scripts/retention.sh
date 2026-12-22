#!/usr/bin/env bash
# Політика зберігання: видаляє записи журналу аудиту старші за N днів (за замовчуванням 365).
# Виконується від власника схеми (роль застосунку не може змінювати audit_log); тригер незмінності
# обходиться лише в цій сесії (session_replication_role = replica, потрібні права суперкористувача).
# Запускайте за розкладом (cron/systemd timer), записи про сам запуск лишаються в журналі Postgres.
set -euo pipefail
cd "$(dirname "$0")/.."
days="${1:-365}"
[[ "$days" =~ ^[0-9]+$ ]] || { echo "usage: retention.sh [days]"; exit 1; }
docker compose exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -qAt' <<SQL
BEGIN;
SET LOCAL session_replication_role = replica;
WITH gone AS (DELETE FROM audit_log WHERE ts < now() - interval '$days days' RETURNING 1)
SELECT 'deleted audit_log rows: ' || count(*) FROM gone;
COMMIT;
SQL
