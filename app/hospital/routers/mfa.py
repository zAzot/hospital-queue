from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from ..audit import AuditService
from ..common.errors import conflict
from ..deps import get_audit, get_session, get_tokens, get_totp, authorize
from ..models import Account
from ..schemas import MfaDisableRequest, MfaEnableRequest, MfaSetupResponse
from ..security import TokenService, Totp, verify_password

router = APIRouter(prefix="/mfa", tags=["mfa"], dependencies=[Depends(authorize)])


@router.post("/setup", response_model=MfaSetupResponse)
async def setup(
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    totp: Totp = Depends(get_totp),
):
    """Генерує новий секрет TOTP. MFA вмикається лише після підтвердження кодом (/mfa/enable)."""
    if account.mfa_enabled:
        raise conflict("MFA is already enabled")
    account.totp_secret = totp.new_secret()
    await session.commit()
    return MfaSetupResponse(secret=account.totp_secret, otpauth_uri=totp.uri(account.totp_secret, account.email))


@router.post("/enable")
async def enable(
    data: MfaEnableRequest,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    totp: Totp = Depends(get_totp),
    audit: AuditService = Depends(get_audit),
):
    if account.mfa_enabled or not account.totp_secret:
        raise conflict("Call /mfa/setup first")
    if not await totp.verify(account.id, account.totp_secret, data.otp):
        raise conflict("Invalid one-time code")
    account.mfa_enabled = True
    await audit.add_and_commit(session, request, account, "mfa_enabled", target_type="account", target_id=account.id)
    return {"message": "MFA enabled"}


@router.post("/disable")
async def disable(
    data: MfaDisableRequest,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    totp: Totp = Depends(get_totp),
    tokens: TokenService = Depends(get_tokens),
    audit: AuditService = Depends(get_audit),
):
    if not account.mfa_enabled:
        raise conflict("MFA is not enabled")
    if not await verify_password(data.password, account.password_hash):
        raise conflict("Incorrect password")
    if not await totp.verify(account.id, account.totp_secret or "", data.otp):
        raise conflict("Invalid one-time code")
    account.mfa_enabled = False
    account.totp_secret = None
    await audit.add_and_commit(session, request, account, "mfa_disabled", target_type="account", target_id=account.id)
    await tokens.revoke_all(account.id)
    return {"message": "MFA disabled; please sign in again"}
