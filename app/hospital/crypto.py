import json
from typing import Any, Optional

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from sqlalchemy import Text
from sqlalchemy.types import TypeDecorator

_fernet: Optional[MultiFernet] = None


def configure(keys: str) -> None:
    """keys: Fernet-ключі через кому. Перший шифрує, усі розшифровують (ротація ключів)."""
    global _fernet
    _fernet = MultiFernet([Fernet(k.strip()) for k in keys.split(",") if k.strip()])


def _f() -> MultiFernet:
    if _fernet is None:
        raise RuntimeError("crypto.configure() was not called")
    return _fernet


def encrypt(text: str) -> str:
    return _f().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    return _f().decrypt(token.encode()).decode()


def rotate(token: str) -> str:
    """Перешифровує токен першим ключем."""
    return _f().rotate(token.encode()).decode()


class EncryptedJSON(TypeDecorator):
    """JSON, що зберігається в БД лише у зашифрованому вигляді (Fernet)."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect) -> Optional[str]:
        return None if value is None else encrypt(json.dumps(value, ensure_ascii=False))

    def process_result_value(self, value: Optional[str], dialect) -> Any:
        if value is None:
            return None
        try:
            return json.loads(decrypt(value))
        except InvalidToken:
            return json.loads(value)  # старий незашифрований запис; буде зашифрований при наступному збереженні


class EncryptedString(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else encrypt(value)

    def process_result_value(self, value: Optional[str], dialect) -> Optional[str]:
        return None if value is None else decrypt(value)
