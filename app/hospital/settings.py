import os
from functools import lru_cache
from typing import Optional

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

_SECRETS_DIR = os.environ.get("SECRETS_DIR", "/run/secrets")


class Settings(BaseSettings):
    """Секрети читаються з файлів Docker secrets (/run/secrets/<ім'я_поля>) або зі змінних середовища."""

    model_config = SettingsConfigDict(
        env_file=".env",
        extra="ignore",
        secrets_dir=_SECRETS_DIR if os.path.isdir(_SECRETS_DIR) else None,
    )

    # --- База даних: або готовий URL, або складові (пароль із секрету) ---
    database_url: Optional[str] = None
    db_host: str = "pgbouncer"
    db_port: int = 5432
    db_user: str = "app"
    db_name: str = "hospital"
    db_password: Optional[SecretStr] = None
    db_ssl_ca: Optional[str] = Field(default=None, description="шлях до CA: вмикає TLS із перевіркою сертифіката")

    # --- Redis: або URL, або складові; за наявності redis_sentinels працює через Sentinel ---
    redis_url: Optional[str] = None
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_user: str = "app"
    redis_password: Optional[SecretStr] = None
    redis_sentinels: str = Field(default="", description="host:port,host:port")
    redis_master_name: str = "mymaster"
    redis_tls_ca: Optional[str] = Field(default=None, description="шлях до CA: вмикає TLS до Redis/Sentinel")

    # --- Автентифікація ---
    jwt_secret: SecretStr = Field(min_length=32)
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_days: int = 7
    password_min_length: int = 12
    password_min_score: int = 3
    lockout_attempts: int = 5
    lockout_minutes: int = 15
    mfa_issuer: str = "HospitalQueue"
    mfa_required_roles: list[str] = ["admin", "staff"]

    # --- Шифрування полів (Fernet-ключі через кому; перший шифрує, решта лише розшифровують) ---
    data_encryption_keys: SecretStr = Field(min_length=44)

    # --- Фонове обслуговування (0 вимикає) ---
    reconcile_interval_seconds: int = 300
    reconcile_autofix: bool = False
    outbox_compact_interval_seconds: int = 86400

    # --- Предметна область ---
    avg_visit_minutes: int = 15
    rooms_per_doctor: int = 5

    casbin_model: str = "policy/model.conf"
    casbin_policy: str = "policy/policy.csv"

    enable_docs: bool = False
    log_level: str = "INFO"

    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        password = self.db_password.get_secret_value() if self.db_password else None
        return URL.create(
            "postgresql+asyncpg",
            username=self.db_user,
            password=password,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        ).render_as_string(hide_password=False)

    def sentinel_list(self) -> list[tuple[str, int]]:
        pairs = []
        for item in filter(None, (s.strip() for s in self.redis_sentinels.split(","))):
            host, _, port = item.partition(":")
            pairs.append((host, int(port or 26379)))
        return pairs


@lru_cache
def get_settings() -> Settings:
    return Settings()
