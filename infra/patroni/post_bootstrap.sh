#!/bin/sh
# Виконується Patroni один раз на новому кластері (лише на першому вузлі): база, роль застосунку без DDL.
# Patroni передає рядок підключення у форматі libpq key=value ("dbname=postgres user=... host=..."), тому -d "$1".
set -e
APP_PW=$(cat /run/secrets/db_password)
OWNER=${POSTGRES_USER:-hospital}
DB=${POSTGRES_DB:-hospital}

psql -d "$1" -v ON_ERROR_STOP=1 <<EOSQL
CREATE DATABASE ${DB} OWNER ${OWNER};
CREATE ROLE app LOGIN PASSWORD '${APP_PW}';
\connect ${DB}
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${OWNER} IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app;
ALTER DEFAULT PRIVILEGES FOR ROLE ${OWNER} IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO app;
EOSQL