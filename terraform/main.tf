data "aws_caller_identity" "current" {}

module "network" {
  source = "./modules/network"

  name       = var.project
  cidr_block = "10.20.0.0/16"
}

module "backups" {
  source = "./modules/backups"

  bucket_name = "${var.project}-backups-${data.aws_caller_identity.current.account_id}"
}

module "compute" {
  source = "./modules/compute"

  name            = var.project
  vpc_id          = module.network.vpc_id
  subnet_id       = module.network.public_subnet_id
  instance_type   = var.instance_type
  root_volume_gb  = var.root_volume_gb
  allowed_cidrs   = var.allowed_cidrs
  repo_url        = var.repo_url
  repo_ref        = var.repo_ref
  compose_version = var.compose_version
  backup_bucket   = module.backups.bucket_name
  backup_arn      = module.backups.bucket_arn
}

# Сповіщення про витрати: перше, що слід застосувати в новому акаунті.
resource "aws_budgets_budget" "monthly" {
  name         = "${var.project}-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
