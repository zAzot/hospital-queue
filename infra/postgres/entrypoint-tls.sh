#!/bin/sh
# Postgres вимагає, щоб ключ мав права 0600 і належав користувачу postgres, а Docker secrets змонтовані як 0444.
# Тому ключ копіюється всередину контейнера з потрібними правами, після чого запускається штатний entrypoint.
set -e
install -o postgres -g postgres -m 600 /run/secrets/tls_server_key /var/lib/postgresql/server.key
install -o postgres -g postgres -m 644 /run/secrets/tls_server_crt /var/lib/postgresql/server.crt
exec docker-entrypoint.sh "$@"
