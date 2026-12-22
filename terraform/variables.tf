variable "region" {
  description = "Регіон AWS."
  type        = string
  default     = "eu-central-1"
}

variable "project" {
  description = "Префікс імен ресурсів і значення тегу Project."
  type        = string
  default     = "hospital-queue"
}

variable "instance_type" {
  description = "Тип EC2. Повний стек із Prometheus і Grafana потребує щонайменше 2 ГБ пам'яті (t3.small)."
  type        = string
  default     = "t3.small"
}

variable "root_volume_gb" {
  description = "Розмір кореневого EBS-тому (gp3, шифрований)."
  type        = number
  default     = 20
}

variable "allowed_cidrs" {
  description = "Звідки дозволено HTTP/HTTPS. Для демо відкрито всім; звузьте для закритого стенду."
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "repo_url" {
  description = "Публічний репозиторій із docker-compose.yml, який клонує сервер при старті."
  type        = string
  default     = "https://github.com/zAzot/hospital-queue.git"
}

variable "repo_ref" {
  description = "Гілка або тег для клонування."
  type        = string
  default     = "main"
}

variable "compose_version" {
  description = "Версія Docker Compose (плагін ставиться з релізу GitHub із перевіркою SHA-256)."
  type        = string
  default     = "v5.8.1"
}

variable "budget_limit_usd" {
  description = "Місячний ліміт витрат у USD, після 80% якого приходить сповіщення."
  type        = number
  default     = 10
}

variable "budget_email" {
  description = "Пошта для бюджетних сповіщень. Задайте у terraform.tfvars (файл не потрапляє в git)."
  type        = string
}
