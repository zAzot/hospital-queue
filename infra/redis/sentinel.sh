#!/bin/sh
# Конфігурація Sentinel генерується під час старту: пароль береться з Docker secret, а не з образу.
set -e
PW=$(cat /run/secrets/redis_admin_password)
cat > /tmp/sentinel.conf <<EOF
port 0
tls-port 26379
tls-cert-file /run/secrets/tls_server_crt
tls-key-file /run/secrets/tls_server_key
tls-ca-cert-file /run/secrets/tls_ca
tls-auth-clients no
tls-replication yes
sentinel monitor mymaster 172.31.251.10 6379 2
sentinel auth-pass mymaster $PW
sentinel down-after-milliseconds mymaster 5000
sentinel failover-timeout mymaster 15000
EOF
exec redis-sentinel /tmp/sentinel.conf
