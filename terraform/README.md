# Terraform: розгортання в AWS

Інфраструктура як код для запуску того самого Docker Compose-стека на одному сервері EC2.

> **Статус: код перевірено статично, у реальному акаунті AWS не розгортався.** У CI проходять `terraform fmt`,
> `validate`, `tflint` і `checkov`. `plan` і `apply` потребують облікових даних AWS і поки не виконувались.

## Що створюється

```
terraform/
├── bootstrap/        # одноразово: S3-бакет для state (версіонування, SSE, без публічного доступу)
├── modules/network/  # VPC, одна публічна підмережа, Internet Gateway, default SG без правил
├── modules/compute/  # EC2 (Amazon Linux 2023), Elastic IP, security group, IAM-роль з SSM, user-data
├── modules/backups/  # S3-бакет для зашифрованих дампів Postgres (lifecycle 90 днів)
└── main.tf           # складання модулів + AWS Budgets
```

Сервер при першому запуску ставить Docker і Compose (із перевіркою SHA-256), клонує цей репозиторій, генерує секрети
та сертифікати **на самому сервері**, піднімає `docker compose up -d --build` і ставить щоденний бекап у S3.

## Рішення і компроміси

| Рішення | Чому |
|---|---|
| Один EC2 із Compose, а не ECS/EKS | Той самий стек, мінімальна вартість; Kubernetes уже показано в `k8s/` |
| Без NAT Gateway і ALB | NAT ≈ $32/міс, ALB ≈ $16/міс; сервер має Elastic IP, вхід обмежує security group |
| Без SSH, доступ через SSM Session Manager | Немає ключів і відкритого порту 22 |
| IMDSv2 обов'язковий, hop limit 1 | Контейнери не дістануть метадані інстанса |
| Шифрований gp3, S3 без публічного доступу | Базова гігієна безпеки |
| State в S3 з `use_lockfile` | Блокування без DynamoDB (Terraform ≥ 1.10) |
| Бюджет із сповіщеннями 80% / 100% | Захист від несподіваного рахунку |

## Обмеження (чесно)

- Один сервер: немає відмовостійкості, оновлення перезапускають стек. Postgres працює в контейнері, а не в RDS.
- Сертифікат TLS самопідписаний: браузер попередить. Для справжнього домену потрібні Route 53 і Let's Encrypt.
- `t3.small` не входить у безкоштовний рівень; повний стек із Prometheus і Grafana не вміщається в 1 ГБ.
- Парольна фраза бекапів (`secrets/backup_passphrase`) лежить лише на сервері. Якщо втратити сервер без копії фрази,
  дампи з S3 не відновити. Збережіть її окремо (менеджер паролів).
- `plan` у CI не виконується: потрібна OIDC-роль GitHub Actions у вашому акаунті (наступний крок).
- `.terraform.lock.hcl` ще не закомічено: його створює `terraform init` на машині з Terraform.

## Як користуватись (потрібен акаунт AWS)

Облікові дані налаштовуйте самі (`aws configure sso` або змінні середовища). Не додавайте їх у git.

```bash
# 0. Бюджет і MFA для кореневого користувача: перш ніж щось створювати.

# 1. Бакет для state (один раз)
cd terraform/bootstrap && terraform init && terraform apply

# 2. Основний каталог
cd .. && cp backend.hcl.example backend.hcl            # підставте ім'я бакета
cp terraform.tfvars.example terraform.tfvars            # вкажіть budget_email
terraform init -backend-config=backend.hcl
terraform plan
terraform apply

# 3. Доступ без SSH і перший суперадмін
aws ssm start-session --target <instance_id>
cd /opt/hospital-queue && docker compose exec -T app python -m hospital.cli create-admin ...

# 4. Після демонстрації: прибрати все, щоб не платити
terraform destroy
```

Орієнтовна вартість (eu-central-1, станом на момент написання, перевірте калькулятор AWS): `t3.small` ≈ $17/міс,
Elastic IP на запущеному сервері безкоштовний, 20 ГБ gp3 ≈ $2, S3 копійки. Розгортання на кілька годин коштує центи.
