#!/usr/bin/env bash
# Ручне перемикання Postgres на репліку (docker-compose.ha.yml). Автоматичного failover тут немає:
# для нього потрібні Patroni/CloudNativePG. Використовуйте лише після підтвердженої втрати primary.
set -euo pipefail
cd "$(dirname "$0")/.."
f=(-f docker-compose.yml -f docker-compose.ha.yml)
docker compose "${f[@]}" exec -T postgres-replica su-exec postgres pg_ctl promote -D /var/lib/postgresql/data
cat <<'EOF'
Репліку підвищено до primary. Далі:
  1. У infra/pgbouncer/pgbouncer.ini змініть host=postgres на host=postgres-replica і перезапустіть pgbouncer.
  2. Не запускайте старий primary з тим самим томом (split-brain): перебудуйте його як нову репліку.
  3. Перевірте: docker compose exec app python -m hospital.cli reconcile
EOF
