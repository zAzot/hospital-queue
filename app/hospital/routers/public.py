from typing import Annotated, Optional

from fastapi import APIRouter, Depends, Form, Request, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import AuditService
from ..common.accounts import create_account
from ..common.db import commit_or_conflict
from ..common.errors import too_many, unauthorized
from ..deps import (
    check_account_active,
    get_audit,
    get_guard,
    get_session,
    get_token_payload,
    get_tokens,
    get_totp,
    optional_account,
)
from ..logging import get_logger
from ..models import Account
from ..schemas import LogoutRequest, RefreshRequest, Token, UserCreate
from ..security import (
    DUMMY_HASH,
    LoginGuard,
    TokenPayload,
    TokenService,
    Totp,
    verify_password,
)

router = APIRouter(tags=["public"])
log = get_logger()


class LoginForm(BaseModel):
    """OAuth2 password-форма з додатковим одноразовим кодом MFA."""

    model_config = ConfigDict(extra="ignore")
    username: str
    password: str
    otp: Optional[str] = None


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def register(
    data: Annotated[UserCreate, Form()],
    request: Request,
    session: AsyncSession = Depends(get_session),
    audit: AuditService = Depends(get_audit),
):
    account = await create_account(session, data, "user")
    audit.add(session, request, account, "user_registered", target_type="account", target_id=account.id)
    await commit_or_conflict(session, "Email or username already registered")
    return {"message": "User registered successfully", "username": account.username, "email": account.email}


@router.post("/token", response_model=Token)
async def login(
    form: Annotated[LoginForm, Form()],
    request: Request,
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    guard: LoginGuard = Depends(get_guard),
    totp: Totp = Depends(get_totp),
    audit: AuditService = Depends(get_audit),
):
    login_name = form.username
    if await guard.is_locked(login_name):
        await audit.record(request, None, "login_locked", login=login_name)
        raise too_many()
    account = await session.scalar(
        select(Account).where(or_(Account.email == login_name, Account.username == login_name))
    )
    # Хеш перевіряється завжди, щоб час відповіді не розкривав існування логіна.
    password_ok = await verify_password(form.password, account.password_hash if account else DUMMY_HASH)
    if account is None or not password_ok:
        await guard.failed(login_name)
        await audit.record(request, account, "login_failed", login=login_name)
        raise unauthorized("Incorrect login or password")
    check_account_active(account)
    if account.mfa_enabled:
        if not form.otp or not await totp.verify(account.id, account.totp_secret or "", form.otp):
            await guard.failed(login_name)
            await audit.record(request, account, "login_failed", login=login_name, reason="otp")
            raise unauthorized("One-time code required or invalid")
    await guard.success(login_name)
    pair = await tokens.issue_pair(account.id)
    await audit.record(request, account, "login_ok", role=account.role)
    return Token(access_token=pair.access_token, refresh_token=pair.refresh_token)


@router.post("/token/refresh", response_model=Token)
async def refresh(
    data: RefreshRequest,
    request: Request,
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    audit: AuditService = Depends(get_audit),
):
    pair, compromised = await tokens.rotate(data.refresh_token)
    if compromised is not None:
        await audit.record(request, compromised, "refresh_reuse_detected")
        raise unauthorized("Refresh token reuse detected; all sessions revoked")
    if pair is None:
        raise unauthorized("Invalid refresh token")
    return Token(access_token=pair.access_token, refresh_token=pair.refresh_token)


@router.post("/logout")
async def logout(
    request: Request,
    data: LogoutRequest | None = None,
    payload: TokenPayload = Depends(get_token_payload),
    tokens: TokenService = Depends(get_tokens),
    audit: AuditService = Depends(get_audit),
):
    await tokens.revoke(payload)
    if data and data.refresh_token:
        await tokens.drop_refresh(data.refresh_token)
    await audit.record(request, payload.sub, "logout")
    return {"message": "Successfully logged out"}


@router.get("/home")
async def home(account: Account | None = Depends(optional_account)):
    if account is None:
        return RedirectResponse(url="/login")
    return RedirectResponse(url=f"/{account.role}/home")


@router.get("/login")
@router.get("/register")
@router.get("/maintenance")
async def stub_page():
    return {"detail": "stub"}
