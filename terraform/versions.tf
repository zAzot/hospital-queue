terraform {
  required_version = ">= 1.10"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }

  # Параметри бекенда передаються при ініціалізації: terraform init -backend-config=backend.hcl
  # (див. backend.hcl.example). Бакет створює каталог bootstrap/.
  backend "s3" {}
}

provider "aws" {
  region = var.region

  default_tags {
    tags = {
      Project   = var.project
      ManagedBy = "terraform"
    }
  }
}
