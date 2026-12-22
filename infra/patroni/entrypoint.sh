#!/bin/sh
# Готує TLS-ключ (Postgres вимагає права 0600 і власника postgres), генерує конфігурацію Patroni із секретів
# і запускає Patroni від імені користувача postgres. Patroni сам ініціалізує кластер, обирає лідера та керує реплікою.
set -e

install -o postgres -g postgres -m 600 /run/secrets/tls_server_key /var/lib/postgresql/server.key
install -o postgres -g postgres -m 644 /run/secrets/tls_server_crt /var/lib/postgresql/server.crt
mkdir -p /var/lib/postgresql/data && chown postgres:postgres /var/lib/postgresql/data && chmod 700 /var/lib/postgresql/data

SUPERUSER=${POSTGRES_USER:-hospital}
SUPER_PW=$(cat /run/secrets/postgres_password)
REPL_PW=$(cat /run/secrets/replication_password)

cat > /tmp/patroni.yml <<EOF
scope: hospital
name: ${PATRONI_NAME}

restapi:
  listen: 0.0.0.0:8008
  connect_address: ${PATRONI_NAME}:8008

etcd3:
  host: etcd:2379

bootstrap:
  dcs:
    ttl: 30
    loop_wait: 10
    retry_timeout: 10
    maximum_lag_on_failover: 1048576
    postgresql:
      use_pg_rewind: true
      use_slots: true
      parameters:
        wal_level: replica
        hot_standby: "on"
        max_wal_senders: 10
        max_replication_slots: 10
        wal_log_hints: "on"
        password_encryption: scram-sha-256
        ssl: "on"
        ssl_cert_file: /var/lib/postgresql/server.crt
        ssl_key_file: /var/lib/postgresql/server.key
  initdb:
    - encoding: UTF8
    - data-checksums
    - auth-host: scram-sha-256
  pg_hba:
    - local all all trust
    - hostnossl all all 172.31.251.0/24 reject
    - hostssl replication replicator all scram-sha-256
    - hostssl all all all scram-sha-256
  post_bootstrap: /post_bootstrap.sh

postgresql:
  listen: 0.0.0.0:5432
  connect_address: ${PATRONI_NAME}:5432
  data_dir: /var/lib/postgresql/data/pgdata
  bin_dir: /usr/lib/postgresql/16/bin
  pgpass: /tmp/pgpass
  authentication:
    superuser:
      username: ${SUPERUSER}
      password: ${SUPER_PW}
    replication:
      username: replicator
      password: ${REPL_PW}

tags:
  nofailover: false
  noloadbalance: false
EOF
chown postgres:postgres /tmp/patroni.yml && chmod 600 /tmp/patroni.yml

exec gosu postgres /opt/patroni/bin/patroni /tmp/patroni.yml
