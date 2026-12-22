#!/bin/sh
# Виконується один раз під час ініціалізації нового тому Postgres.
# Власник схеми (POSTGRES_USER) виконує міграції; застосунок працює під ролями без DDL.
set -e

APP_PW=$(cat /run/secrets/db_password)
REPL_PW=$(cat /run/secrets/replication_password)

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<EOSQL
CREATE ROLE app LOGIN PASSWORD '$APP_PW';
CREATE ROLE replicator REPLICATION LOGIN PASSWORD '$REPL_PW';
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app;
ALTER DEFAULT PRIVILEGES FOR ROLE $POSTGRES_USER IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app;
ALTER DEFAULT PRIVILEGES FOR ROLE $POSTGRES_USER IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO app;
EOSQL

# Підключення з внутрішньої мережі без TLS відхиляються (першим правилом).
sed -i "1i hostnossl all all 172.31.251.0/24 reject" "$PGDATA/pg_hba.conf"
echo "hostssl replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
