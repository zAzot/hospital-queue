"""Створює каталог secrets/ (Docker secrets) і .env з несекретною конфігурацією.

Існуючі файли не перезаписуються (інакше зламаються вже створені БД та Redis); для ротації видаліть файл і
перезапустіть сервіс.  Запуск: python scripts/init_secrets.py

Також створює внутрішній CA і серверний сертифікат (TLS між застосунком, PgBouncer, Postgres і Redis):
secrets/tls_ca, tls_server_crt, tls_server_key (tls_ca_key лишається лише на хості й нікуди не монтується).
"""
import datetime
import ipaddress
import secrets
from pathlib import Path

from cryptography import x509
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent.parent
SECRETS = ROOT / "secrets"
APP_DB_USER = "app"
INTERNAL_HOSTS = ["postgres", "postgres-replica", "pgbouncer", "redis", "redis-replica",
                  "sentinel-1", "sentinel-2", "sentinel-3", "localhost"]
INTERNAL_IPS = ["127.0.0.1", "172.31.251.10", "172.31.251.11"]


def token() -> str:
    return secrets.token_urlsafe(32)


def write(name: str, value: str) -> str:
    path = SECRETS / name
    if path.exists():
        return path.read_text(encoding="utf-8")
    path.write_text(value, encoding="utf-8")  # без перенового рядка
    try:
        path.chmod(0o444)  # читають контейнери з не-root користувачами; каталог закрити правами хоста
    except OSError:
        pass
    print(f"created secrets/{name}")
    return value


def _pem_key(key) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


def internal_tls() -> None:
    if (SECRETS / "tls_ca").exists():
        return
    now = datetime.datetime.now(datetime.timezone.utc)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hospital-queue internal CA")])
    ca = (
        x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name).public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    sans = [x509.DNSName(h) for h in INTERNAL_HOSTS] + [x509.IPAddress(ipaddress.ip_address(i)) for i in INTERNAL_IPS]
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "hospital-queue internal")]))
        .issuer_name(ca_name).public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5)).not_valid_after(now + datetime.timedelta(days=825))
        .add_extension(x509.SubjectAlternativeName(sans), critical=False)
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    write("tls_ca", ca.public_bytes(serialization.Encoding.PEM).decode())
    write("tls_server_crt", cert.public_bytes(serialization.Encoding.PEM).decode())
    write("tls_server_key", _pem_key(key))
    write("tls_ca_key", _pem_key(ca_key))


def main() -> None:
    SECRETS.mkdir(exist_ok=True)
    write("postgres_password", token())
    app_pw = write("db_password", token())
    write("replication_password", token())
    write("redis_admin_password", token())
    write("redis_password", token())
    write("jwt_secret", secrets.token_urlsafe(64))
    write("data_encryption_keys", Fernet.generate_key().decode())
    write("grafana_password", token())
    write("backup_passphrase", token())
    write("pgbouncer_userlist", f'"{APP_DB_USER}" "{app_pw}"\n')
    internal_tls()

    env = ROOT / ".env"
    if not env.exists():
        env.write_text(
            "POSTGRES_USER=hospital\nPOSTGRES_DB=hospital\nAPP_REPLICAS=2\nLOG_LEVEL=INFO\n"
            "ACCESS_TOKEN_EXPIRE_MINUTES=15\n",
            encoding="utf-8",
        )
        print("created .env")


if __name__ == "__main__":
    main()
