"""Створює Kubernetes Secret `hospital-queue-secrets` із файлів каталогу secrets/.

Файли генерує scripts/init_secrets.py (існуючі не перезаписуються). Секрети в git не потрапляють:
каталог secrets/ у .gitignore, а Secret створюється лише в кластері.

Запуск (з кореня репозиторію, kubectl має дивитись на потрібний кластер):
    python k8s/create_secrets.py
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets"
NAMESPACE = "hospital-queue"
KEYS = [
    "postgres_password",
    "db_password",
    "redis_admin_password",
    "redis_password",
    "jwt_secret",
    "data_encryption_keys",
]


def run(cmd: list[str], stdin: str | None = None) -> str:
    result = subprocess.run(cmd, input=stdin, capture_output=True, text=True, cwd=ROOT)
    if result.returncode:
        sys.exit(f"{' '.join(cmd[:3])}... failed:\n{result.stderr}")
    return result.stdout


def main() -> None:
    run([sys.executable, "scripts/init_secrets.py"])
    missing = [k for k in KEYS if not (SECRETS / k).exists()]
    if missing:
        sys.exit(f"немає файлів у secrets/: {missing}")

    # Namespace створюється тут, щоб Secret існував до розгортання; решту (мітки PSS) застосує kustomize.
    ns = run(["kubectl", "create", "namespace", NAMESPACE, "--dry-run=client", "-o", "yaml"])
    run(["kubectl", "apply", "-f", "-"], stdin=ns)

    cmd = ["kubectl", "-n", NAMESPACE, "create", "secret", "generic", "hospital-queue-secrets",
           "--dry-run=client", "-o", "yaml"]
    for key in KEYS:
        cmd.append(f"--from-file={key}={SECRETS / key}")
    manifest = run(cmd)
    run(["kubectl", "apply", "-f", "-"], stdin=manifest)
    print("secret/hospital-queue-secrets applied")


if __name__ == "__main__":
    main()
