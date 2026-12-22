from typing import AsyncIterator

import casbin
from fastapi import Depends, Request
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from .common.errors import forbidden, unauthorized
from .models import Account
from .security import TokenPayload, TokenService
from .settings import Settings

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token", auto_error=False)


def _state(name: str):
    def getter(request: Request):
        return getattr(request.app.state, name)

    getter.__name__ = f"get_{name}"
    return getter


# Єдиний спосіб дістати спільні об'єкти застосунку (раніше кожен роутер робив це по-своєму).
get_settings_dep = _state("settings")
get_tokens = _state("tokens")
get_queues = _state("queues")
get_hub = _state("hub")
get_enforcer = _state("enforcer")
get_audit = _state("audit")
get_guard = _state("guard")
get_totp = _state("totp")
get_redis = _state("redis")


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.sessionmaker() as session:
        yield session


async def get_token_payload(
    token: str | None = Depends(oauth2_scheme), tokens: TokenService = Depends(get_tokens)
) -> TokenPayload:
    payload = await tokens.verify(token) if token else None
    if payload is None:
        raise unauthorized()
    return payload


def check_account_active(account: Account) -> None:
    if account.role == "staff" and account.fired_at is not None:
        raise forbidden("Account is deactivated")


async def current_account(
    payload: TokenPayload = Depends(get_token_payload), session: AsyncSession = Depends(get_session)
) -> Account:
    """Роль і стан акаунта читаються з БД на кожен запит, а не з токена."""
    account = await session.get(Account, payload.sub)
    if account is None:
        raise unauthorized()
    check_account_active(account)
    return account


async def authenticated(
    request: Request,
    account: Account = Depends(current_account),
    settings: Settings = Depends(get_settings_dep),
) -> Account:
    """Будь-яка роль; для ролей із обов'язковим MFA без увімкненого MFA доступний лише /mfa/*."""
    if (
        account.role in settings.mfa_required_roles
        and not account.mfa_enabled
        and not request.url.path.startswith("/mfa")
    ):
        raise forbidden("MFA enrollment required: use /mfa/setup and /mfa/enable")
    return account


async def authorize(
    request: Request,
    account: Account = Depends(authenticated),
    enforcer: casbin.Enforcer = Depends(get_enforcer),
) -> Account:
    if not enforcer.enforce(account.role, request.url.path, request.method):
        raise forbidden()
    return account


async def optional_account(
    token: str | None = Depends(oauth2_scheme),
    tokens: TokenService = Depends(get_tokens),
    session: AsyncSession = Depends(get_session),
) -> Account | None:
    payload = await tokens.verify(token) if token else None
    return await session.get(Account, payload.sub) if payload else None
