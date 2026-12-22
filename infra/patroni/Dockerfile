FROM postgres:16.6

RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && apt-get install -y --no-install-recommends python3 python3-venv curl \
 && python3 -m venv /opt/patroni \
 && /opt/patroni/bin/pip install --no-cache-dir "patroni[etcd3]==4.1.5" psycopg2-binary==2.9.13 \
 && rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh post_bootstrap.sh /
RUN chmod 755 /entrypoint.sh /post_bootstrap.sh

# Запускається під root лише для підготовки сертифікатів і прав на каталог даних, далі Patroni працює як postgres.
ENTRYPOINT ["sh", "/entrypoint.sh"]
