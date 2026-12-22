#!/usr/bin/env bash
# Зашифрований логічний бекап Postgres (AES-256, ключ у secrets/backup_passphrase).
# Зберігайте backups/ та secrets/backup_passphrase в РІЗНИХ місцях; перевіряйте відновлення (restore.sh) регулярно.
# Redis окремо не бекапиться: черги відновлюються з outbox (python -m hospital.cli rebuild-queues).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p backups
out="backups/hospital-$(date +%Y%m%d-%H%M%S).dump.enc"
docker compose exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' \
  | openssl enc -aes-256-cbc -pbkdf2 -salt -pass file:secrets/backup_passphrase -out "$out"
test -s "$out"
echo "$out"
