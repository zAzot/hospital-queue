# Hospital queue (Project 528 v2)

[![ci](https://github.com/zAzot/hospital-queue/actions/workflows/ci.yml/badge.svg)](https://github.com/zAzot/hospital-queue/actions/workflows/ci.yml)

API черг до лікарів на готових компонентах замість самописної інфраструктури, з посиленою безпекою,
резервуванням даних і спільним шаром коду.

> **Kubernetes:** той самий стек розгортається в Kubernetes (Kustomize, kind) з NetworkPolicy, PSS `restricted`, HPA
> і e2e-смоук-тестом у CI. Див. [k8s/README.md](k8s/README.md).

## Архітектура

| Було (MK1) | Стало |
|---|---|
| Broker (балансувальник, фальшива реплікація) | **Traefik** (TLS, HSTS, балансування, health-check, ліміт входу) |
| Synchronizer (скан портів, ролі, failover через Docker SDK) | DNS Docker/Compose + `healthcheck`; Redis Sentinel; ручний promote Postgres |
| Main-DB (TCP-проксі, що логував трафік) | **PgBouncer** + **Postgres** з окремими ролями (застосунок без DDL) |
| Queue-DB (SQLite) | **Redis** (черги, статуси, відкликані токени, Pub/Sub) + outbox у Postgres |
| `python-jose`, сесії в Queue-DB | **PyJWT**, refresh-токени з ротацією, MFA (TOTP) |
| `if role == ...` | **Casbin** (`app/policy/`) + перевірки доступу за лікарнею |
| Конфіг у `.env` | **Docker secrets** + pydantic-settings |

Спільний код (раніше дублювався по роутерах) живе в `app/hospital/common/`:
`errors` (єдині HTTP-помилки), `db` (`get_or_404`, `commit_or_conflict`), `access` (права: суперадмін, лікарня, власний
кабінет, підписка на чергу), `events` (повідомлення реального часу, стан кабінету за замовчуванням), `accounts`
(єдине створення акаунтів). Об'єкти застосунку (`settings`, `tokens`, `queues`, `audit` тощо) отримуються однаково через `deps`.

## Запуск

```bash
python scripts/init_secrets.py        # secrets/ (Docker secrets) і .env з несекретною конфігурацією
python scripts/gen_dev_cert.py        # самопідписаний TLS-сертифікат для розробки
docker compose up -d --build
docker compose exec -T -e ADMIN_PASSWORD='<надійний пароль>' app \
    python -m hospital.cli create-admin --username root --email root@example.com
```

- API: `https://localhost` (HTTP перенаправляється на HTTPS). Документація OpenAPI вимкнена (`ENABLE_DOCS=true` вмикає).
- Перший вхід адміна: до реєстрації MFA (`POST /mfa/setup`, `POST /mfa/enable`) доступний лише `/mfa/*`.
  MFA обов'язковий для ролей `admin` і `staff` (змінна `MFA_REQUIRED_ROLES`, JSON-список, напр. `["admin"]`).
- Grafana: `http://127.0.0.1:3000` (пароль у `secrets/grafana_password`).
- Масштабування: `APP_REPLICAS=4 docker compose up -d`.
- Високодоступний режим: `docker compose -f docker-compose.yml -f docker-compose.ha.yml up -d`
  (Redis master + replica + 3 Sentinel, streaming-репліка Postgres).

Для production замініть сертифікат на справжній (Let's Encrypt/корпоративний CA) і не комітьте `secrets/`.

## Безпека

- **Секрети:** лише у файлах Docker secrets; у `.env` немає паролів; статичного admin-коду немає. Адмін створюється командою CLI.
- **Паролі:** мінімум 12 символів і оцінка zxcvbn >= 3; Argon2; перевірка пароля виконується завжди (однаковий час для
  неіснуючого логіна); блокування логіна після 5 невдач на 15 хв (однаково для існуючих і неіснуючих логінів); ліміт у Traefik.
- **Токени:** access 15 хв (`sub`, `jti`, `iat`, `exp`, без ролі), refresh 7 днів з ротацією; повторне використання
  refresh відкликає всі сесії акаунта; logout, зміна пароля, звільнення, видалення діють миттєво (Redis).
- **MFA:** TOTP, код одноразовий (захист від повторного використання), секрет зашифрований у БД.
- **Доступ:** роль читається з БД; адміністратор може бути прив'язаний до лікарні (бачить лише її), суперадмін без лікарні;
  лікар керує лише своєю чергою; історію пацієнта бачить лише лікар, до якого пацієнт у черзі або чию лікарню відвідував
  (відмова не відрізняється від «не знайдено»); WebSocket: токен першим повідомленням (не в URL) і перевірка належності.
- **Дані:** `medical_history` і TOTP-секрети шифруються Fernet (ключі `DATA_ENCRYPTION_KEYS`, ротація:
  додайте новий ключ першим і виконайте `python -m hospital.cli rotate-keys`); журнал аудиту append-only на рівні прав БД
  (роль `app` має лише INSERT/SELECT); експорт власних даних `GET /user/export`; видалення акаунта.
- **Інфраструктура:** TLS 1.2+, HSTS, заголовки безпеки; Redis з ACL (користувач `app` без небезпечних команд) і
  `noeviction`; Postgres: окрема роль без DDL, SCRAM; контейнер застосунку: не root, `read_only`, `cap_drop: ALL`,
  `no-new-privileges`; Traefik отримує лише read-only список контейнерів через `docker-socket-proxy`;
  `X-Forwarded-*` приймаються лише від підмережі Traefik; мережі `backend`/`socket` ізольовані (`internal`).
- **Ланцюг постачання:** CI (`.github/workflows/ci.yml`): тести, bandit, pip-audit, gitleaks, Trivy, перевірка compose;
  `renovate.json` для оновлень. Версії залежностей закріплені (на момент останнього аудиту відомих вразливостей немає).

## Дані та відновлення

- **Postgres:** `scripts/backup.sh` (зашифрований дамп, ключ `secrets/backup_passphrase`), `scripts/restore.sh`.
  У HA-режимі є streaming-репліка зі слотом; `scripts/promote-replica.sh` вручну підвищує її до primary.
- **Redis:** AOF + (HA) репліка і Sentinel; автоматичне перемикання master за ~10 с перевірено. Вузли мають статичні IP
  (Sentinel не працює з DNS-іменами зупинених контейнерів).
- **Outbox:** кожна зміна черги пишеться в `queue_events` (Postgres). Команди:
  `python -m hospital.cli reconcile [--fix]` (звірка Redis з outbox), `rebuild-queues [--force]` (відновлення черг після втрати Redis).
- **Ідемпотентність:** заголовок `Idempotency-Key` для `POST /user/queue/add` та `POST /staff/queue/remove_first`.

## Експлуатація

**Режими запуску**

| Режим | Команда | Що дає |
|---|---|---|
| Базовий | `docker compose up -d --build` | один Postgres, один Redis |
| HA | `-f docker-compose.yml -f docker-compose.ha.yml` | Redis + репліка + 3 Sentinel (автоперемикання ~10 с), streaming-репліка Postgres (ручний promote) |
| Patroni | `-f docker-compose.yml -f docker-compose.patroni.yml` | автоматичний failover Postgres (~20 с): 2 вузли Patroni + etcd + HAProxy; розгортання перевірено, вузол-лідер вбито, дані збережені, старий лідер повернувся реплікою |

Режими HA і Patroni взаємовиключні: HA-файл додає репліку Postgres, яка не потрібна разом із Patroni (їх комбінація не перевірялась).

**Резервні копії та відновлення**

- `scripts/backup.sh` / `restore.sh`: логічний зашифрований дамп (`CONFIRM=yes` для автоматизації). Після відновлення знову застосовуються права на `audit_log`.
- `scripts/backup-pitr.sh` + `restore-pitr.sh`: базовий бекап + архів WAL; відновлення на довільний момент часу в окремий контейнер.
  `scripts/pitr_drill.sh` автоматично перевіряє весь цикл (дані після контрольної точки не потрапляють у відновлену БД).
- `scripts/retention.sh [днів]`: видалення старих записів `audit_log` від імені власника схеми (тригери незмінності обходяться лише в цій сесії).
- Планова звірка черг (кожні 5 хв) і щодобове стискання outbox працюють у фоні; ручний запуск: `python -m hospital.cli reconcile|compact-outbox`.

**Спостереження:** Prometheus збирає метрики реплік, 6 алертів (`infra/prometheus/alerts.yml`) і дашборд Grafana «Hospital queue: огляд».
Алерти бачить Prometheus; для сповіщень підключіть Alertmanager.

**Доставка подій у реальному часі:** WebSocket отримує події з Redis Streams; кожна має `event_id`. Після розриву клієнт передає
`{"token": "...", "last_event_id": "<останній>"}` першим повідомленням і отримує пропущені події (до 1000 на лікаря).

## Тести

```bash
cd app && pip install -r requirements-dev.txt && pytest          # 57 тестів, Docker не потрібен
python scripts/smoke_test.py                                      # живий тест працюючого стеку (див. docstring)
bash scripts/pitr_drill.sh                                        # перевірка відновлення на момент часу (потрібен стек)
```
## Зміни відносно першої версії v2

- `/admin/register` та `ADMIN_CODE` прибрано: адмін створюється CLI, наступні (`POST /admin/admins/add`) лише суперадміном.
  `POST /admin/delete` вимагає пароль адміністратора, що виконує дію.
- Створення і зміна паролів вимагають 12+ символів; `POST /token` приймає необов'язкове поле `otp` і повертає `refresh_token`.
- `POST /logout` може приймати `{"refresh_token": ...}`.
- Таблиці `audit_log`, `queue_events`, колонки `accounts.totp_secret`, `accounts.mfa_enabled`; `patients.medical_history` став
  зашифрованим TEXT (міграція `0002`).
- Для чистого старту після оновлення схеми та ролей БД потрібен новий том Postgres (`docker compose down -v`).

## Відомі обмеження

- Patroni-режим має один вузол etcd (для production потрібні 3) і не підтримує `backup*.sh`/WAL-архів (вони звертаються до одиночного сервісу `postgres`).
- Перемикання Postgres (Patroni, ~20 с) перериває відкриті з'єднання; застосунок відновлюється після перепідключення PgBouncer.
- Redis і Postgres у Compose без шифрування дисків; шифрування даних на рівні полів уже є для історії хвороб і TOTP.
- Політика Casbin береться з файлу (змінюється разом із релізом); адаптер Postgres не підключено.
- Мережевий ліміт входу працює за IP на рівні Traefik, а блокування за логіном у застосунку.
- Сертифікат Traefik самопідписаний (для production потрібен справжній); внутрішній CA створює `scripts/init_secrets.py`.
- Відповідність GDPR/закону України (правові підстави, строки зберігання, повідомлення про витоки) потребує окремого процесу.
- Образ перевірено Trivy локально (HIGH/CRITICAL: 0); у CI сканування виконується при кожній зміні.