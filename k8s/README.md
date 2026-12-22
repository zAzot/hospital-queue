# Kubernetes (Kustomize)

Той самий застосунок, що й у Docker Compose, розгорнутий у Kubernetes. Перевірено локально в **kind** (Kubernetes 1.34)
і в CI (job `k8s-e2e`: повне розгортання + наскрізний смоук-тест через ingress).

```
k8s/
├── base/                  # namespace, postgres, redis, app, migrate Job, NetworkPolicy, HPA, PDB
├── overlays/kind/         # Ingress (ingress-nginx), локальний образ
├── kind-cluster.yaml      # кластер kind із прокиданням портів 8080/8443
└── create_secrets.py      # Secret hospital-queue-secrets із каталогу secrets/
```

## Що відповідає чому

| Compose-стек | Kubernetes |
|---|---|
| Traefik (TLS, rate-limit, закриті `/metrics` і `/readyz`) | Ingress `ingress-nginx`: `limit-rpm` на `/token` і `/register`, regex-маршрут без `/metrics` і `/readyz`, ліміт тіла 1 МБ |
| `app` × N реплік, `healthcheck` | Deployment, 2 репліки, `startup`/`readiness`/`liveness` проби, rolling update без простою, `preStop`-пауза |
| `migrate` (service_completed_successfully) | Job `migrate` + initContainer `wait-for-schema` у pod застосунку (чекає на head Alembic) |
| Docker secrets | Secret, змонтований файлами в `/run/secrets` (застосунок читає їх як і раніше); у git секретів немає |
| `read_only`, `cap_drop: ALL`, `no-new-privileges`, не root | `securityContext` на кожному контейнері + Pod Security Standards `restricted` на namespace |
| Мережі `backend`/`socket` (`internal`) | `NetworkPolicy`: default-deny, дозволені лише ingress→app, app→postgres/redis, DNS |
| `APP_REPLICAS=4 docker compose up` | HorizontalPodAutoscaler (CPU 70%, 2–6 реплік) + PodDisruptionBudget |
| Redis ACL, `noeviction`, AOF | те саме, Redis у StatefulSet з PVC |

## Запуск у kind

Потрібні: Docker, `kind`, `kubectl`, Python 3.

```bash
# 1. Кластер (образ вузла закріплено: v1.37 падає з segfault у kubeadm на WSL2)
kind create cluster --config k8s/kind-cluster.yaml --image kindest/node:v1.34.0

# 2. Ingress-контролер
kubectl apply -f https://raw.githubusercontent.com/kubernetes/ingress-nginx/controller-v1.15.1/deploy/static/provider/kind/deploy.yaml
kubectl -n ingress-nginx wait --for=condition=ready pod -l app.kubernetes.io/component=controller --timeout=180s

# 3. Образ застосунку в кластер
docker build -t hospital-queue-app:local app
kind load docker-image hospital-queue-app:local --name hospital-queue

# 4. Секрети (генерує secrets/ і створює Secret у кластері) та розгортання
python k8s/create_secrets.py
kubectl apply -k k8s/overlays/kind
kubectl -n hospital-queue rollout status deployment/app

# 5. Суперадмін і смоук-тест
kubectl -n hospital-queue exec deploy/app -c app -- env ADMIN_PASSWORD='<надійний пароль>' \
    python -m hospital.cli create-admin --username root --email root@example.com
pip install httpx pyotp websockets
ADMIN_PASSWORD='<той самий пароль>' SMOKE_BASE_URL=http://hospital.localtest.me:8080 python scripts/smoke_test.py
```

`hospital.localtest.me` резолвиться в `127.0.0.1`; ingress у kind слухає хостовий порт 8080.

Для HPA потрібен `metrics-server` (у kind: `components.yaml` + аргумент `--kubelet-insecure-tls`).

## Що перевірено

- Усі 24 перевірки `scripts/smoke_test.py` проходять через ingress: логін з MFA, ротація refresh-токенів, WebSocket-події між репліками, ідемпотентність черги, аудит, блокування входу.
- `/docs`, `/metrics`, `/readyz` ззовні дають 404.
- NetworkPolicy: з іншого namespace порти postgres, redis і app недоступні (контроль: `kubernetes.default:443` доступний).
- HPA бачить метрики CPU; rolling update застосунку проходить без простою.

## Обмеження (чесно)

- Postgres і Redis — по одному екземпляру без реплікації та failover. У Compose є режими HA/Patroni; у K8s для цього потрібен оператор (CloudNativePG, Redis Operator), який тут не підключено.
- TLS усередині кластера вимкнений (в Compose є TLS до Postgres/Redis через PgBouncer); ізоляцію забезпечує NetworkPolicy. Ingress у kind працює по HTTP, для TLS потрібен cert-manager.
- `FORWARDED_ALLOW_IPS="*"`: безпечно лише тому, що NetworkPolicy пускає до застосунку тільки ingress-контролер.
- Prometheus/Grafana у K8s не розгорнуті (pod має анотації `prometheus.io/*`); моніторинг лишається в Compose-стеку.
- `ingress-nginx` архівується спільнотою (кінець підтримки 2026-03); для продакшену варто перейти на Gateway API.
