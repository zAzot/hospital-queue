import asyncio
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Optional

import jwt
import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from redis.asyncio import Redis
from zxcvbn import zxcvbn

from .settings import Settings

_ph = PasswordHasher()
DUMMY_HASH = _ph.hash("timing-equalizer")


# --------------------------------------------------------------------------- паролі
async def hash_password(password: str) -> str:
    return await asyncio.to_thread(_ph.hash, password)


async def verify_password(password: str, password_hash: str) -> bool:
    try:
        return await asyncio.to_thread(_ph.verify, password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def check_password_strength(password: str, min_length: int, min_score: int, user_inputs: tuple[str, ...] = ()) -> None:
    """Піднімає ValueError з поясненням, якщо пароль закороткий або надто передбачуваний."""
    if len(password) < min_length:
        raise ValueError(f"Password must be at least {min_length} characters")
    result = zxcvbn(password[:72], user_inputs=list(user_inputs))
    if result["score"] < min_score:
        hint = result["feedback"].get("warning") or "choose a less predictable password"
        raise ValueError(f"Password is too weak: {hint}")


def codes_equal(provided: str, expected: str) -> bool:
    return hmac.compare_digest(provided.encode(), expected.encode())


# --------------------------------------------------------------------------- токени
@dataclass(frozen=True)
class TokenPayload:
    sub: int
    jti: str
    iat_ms: int
    exp: int


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    refresh_token: str


def _ms() -> int:
    return time.time_ns() // 1_000_000


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenService:
    """Access-JWT (sub, jti, iat, exp) + непрозорий refresh-токен із ротацією та виявленням повторного використання.

    Відкликання: окремий jti (logout) або всі токени акаунта (зміна пароля, звільнення, видалення, reuse refresh)
    зберігаються в Redis із TTL, що дорівнює залишку життя токена.
    """

    def __init__(self, settings: Settings, redis: Redis):
        self._secret = settings.jwt_secret.get_secret_value()
        self._alg = settings.jwt_algorithm
        self._ttl = settings.access_token_expire_minutes * 60
        self._refresh_ttl = settings.refresh_token_days * 86400
        self._redis = redis

    # access
    def issue(self, account_id: int) -> str:
        now_ms = _ms()
        now = now_ms // 1000
        claims = {
            "sub": str(account_id),
            "jti": uuid.uuid4().hex,
            "iat": now,
            "iatms": now_ms,
            "exp": now + self._ttl,
        }
        return jwt.encode(claims, self._secret, algorithm=self._alg)

    async def verify(self, token: str) -> Optional[TokenPayload]:
        try:
            raw = jwt.decode(
                token, self._secret, algorithms=[self._alg], options={"require": ["sub", "jti", "iatms", "exp"]}
            )
            payload = TokenPayload(int(raw["sub"]), raw["jti"], int(raw["iatms"]), int(raw["exp"]))
        except (jwt.InvalidTokenError, ValueError):
            return None
        # Одна мережева операція замість двох: прапорець відкликання jti і межа відкликання для всього акаунта.
        revoked_jti, cutoff = await self._redis.mget(f"revoked:jti:{payload.jti}", f"revoked:before:{payload.sub}")
        if revoked_jti is not None:
            return None
        if cutoff is not None and payload.iat_ms < int(cutoff):
            return None
        return payload

    async def revoke(self, payload: TokenPayload) -> None:
        ttl = max(payload.exp - int(time.time()), 1)
        await self._redis.set(f"revoked:jti:{payload.jti}", 1, ex=ttl)

    async def revoke_all(self, account_id: int) -> None:
        await self._redis.set(f"revoked:before:{account_id}", _ms(), ex=max(self._ttl, self._refresh_ttl) + 1)

    # refresh
    async def issue_pair(self, account_id: int) -> TokenPair:
        refresh = secrets.token_urlsafe(48)
        record = {"account_id": account_id, "issued_ms": _ms()}
        await self._redis.set(f"refresh:{_hash(refresh)}", json.dumps(record), ex=self._refresh_ttl)
        return TokenPair(self.issue(account_id), refresh)

    async def rotate(self, refresh_token: str) -> tuple[Optional[TokenPair], Optional[int]]:
        """(пара, None) при успіху; (None, account_id) якщо виявлено повторне використання; (None, None) якщо токен хибний."""
        digest = _hash(refresh_token)
        raw = await self._redis.getdel(f"refresh:{digest}")
        if raw is None:
            owner = await self._redis.get(f"refresh_used:{digest}")
            if owner is not None:
                await self.revoke_all(int(owner))  # старий токен пред'явлено знову: сім'я скомпрометована
                return None, int(owner)
            return None, None
        record = json.loads(raw)
        cutoff = await self._redis.get(f"revoked:before:{record['account_id']}")
        if cutoff is not None and record["issued_ms"] < int(cutoff):
            return None, None
        await self._redis.set(f"refresh_used:{digest}", record["account_id"], ex=self._refresh_ttl)
        return await self.issue_pair(record["account_id"]), None

    async def drop_refresh(self, refresh_token: str) -> None:
        await self._redis.delete(f"refresh:{_hash(refresh_token)}")


# --------------------------------------------------------------------------- блокування входу
class LoginGuard:
    """Лічильник невдалих входів за логіном (однаковий для існуючих і неіснуючих, щоб не розкривати акаунти)."""

    def __init__(self, redis: Redis, attempts: int, window_minutes: int):
        self._r = redis
        self._attempts = attempts
        self._window = window_minutes * 60

    @staticmethod
    def _key(login: str) -> str:
        return f"login_fail:{hashlib.sha256(login.lower().encode()).hexdigest()}"

    async def is_locked(self, login: str) -> bool:
        return int(await self._r.get(self._key(login)) or 0) >= self._attempts

    async def failed(self, login: str) -> int:
        key = self._key(login)
        count = await self._r.incr(key)
        if count == 1 or await self._r.ttl(key) < 0:
            await self._r.expire(key, self._window)
        return count

    async def success(self, login: str) -> None:
        await self._r.delete(self._key(login))


# --------------------------------------------------------------------------- TOTP
class Totp:
    def __init__(self, redis: Redis, issuer: str):
        self._r = redis
        self._issuer = issuer

    @staticmethod
    def new_secret() -> str:
        return pyotp.random_base32()

    def uri(self, secret: str, account_name: str) -> str:
        return pyotp.TOTP(secret).provisioning_uri(name=account_name, issuer_name=self._issuer)

    async def verify(self, account_id: int, secret: str, code: str) -> bool:
        """Перевіряє код (±1 крок) і забороняє повторне використання того самого коду."""
        code = code.strip()
        if not (code.isdigit() and len(code) == 6):
            return False
        if not pyotp.TOTP(secret).verify(code, valid_window=1):
            return False
        return bool(await self._r.set(f"totp_used:{account_id}:{code}", 1, nx=True, ex=90))
