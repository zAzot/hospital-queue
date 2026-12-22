variable "bucket_name" {
  type = string
}

# Дампи Postgres уже зашифровані AES-256 на сервері (scripts/backup.sh);
# бакет додає версіонування, SSE і закритий публічний доступ.
resource "aws_s3_bucket" "backups" {
  # checkov:skip=CKV_AWS_18:журнал доступу до бакета з бекапами надлишковий для демо
  # checkov:skip=CKV_AWS_144:міжрегіональна реплікація виходить за межі безкоштовного демо
  # checkov:skip=CKV2_AWS_62:сповіщення про події бакета не потрібні
  # checkov:skip=CKV_AWS_145:SSE-S3 достатньо, дампи вже зашифровані власним ключем
  bucket = var.bucket_name
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    id     = "expire-old-backups"
    status = "Enabled"

    filter {}

    expiration {
      days = 90
    }

    noncurrent_version_expiration {
      noncurrent_days = 30
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

output "bucket_name" {
  value = aws_s3_bucket.backups.bucket
}

output "bucket_arn" {
  value = aws_s3_bucket.backups.arn
}
