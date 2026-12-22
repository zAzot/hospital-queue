output "public_ip" {
  description = "Elastic IP сервера."
  value       = module.compute.public_ip
}

output "url" {
  description = "Адреса застосунку (самопідписаний сертифікат: браузер попередить)."
  value       = "https://${module.compute.public_ip}"
}

output "ssm_session_command" {
  description = "Доступ до сервера без SSH (потрібен AWS CLI та session-manager-plugin)."
  value       = "aws ssm start-session --target ${module.compute.instance_id} --region ${var.region}"
}

output "backup_bucket" {
  description = "S3-бакет для зашифрованих бекапів Postgres."
  value       = module.backups.bucket_name
}
