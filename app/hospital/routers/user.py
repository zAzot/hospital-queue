from fastapi import APIRouter, Depends, Request
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import outbox
from ..audit import AuditService
from ..common import events
from ..common.db import commit_or_conflict, ensure_unique
from ..common.routes import add_profile_routes
from ..common.errors import conflict, not_found
from ..deps import authorize, get_audit, get_hub, get_queues, get_redis, get_session, get_tokens
from ..idempotency import Idempotency
from ..models import Account, Patient
from ..queues import QueueService
from ..realtime import RealtimeHub
from ..schemas import (
    AccountDeleteRequest,
    EmailUpdateRequest,
    PasswordUpdateRequest,
    QueueAddRequest,
    QueuePositionResponse,
    QueueRemoveRequest,
    Token,
    UserResponse,
    UsernameUpdateRequest,
)
from ..security import TokenService, hash_password, verify_password

router = APIRouter(prefix="/user", tags=["user"], dependencies=[Depends(authorize)])
add_profile_routes(router)


@router.get("/export")
async def export_my_data(
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    audit: AuditService = Depends(get_audit),
):
    """Вивантаження власних даних (право на доступ, GDPR ст. 15)."""
    patient = await session.scalar(select(Patient).where(Patient.account_id == account.id))
    await audit.add_and_commit(session, request, account, "data_export", target_type="account", target_id=account.id)
    return {
        "account": UserResponse.model_validate(account).model_dump(mode="json"),
        "medical_history": patient.medical_history if patient else [],
    }


@router.post("/update-username")
async def update_username(
    data: UsernameUpdateRequest, account: Account = Depends(authorize), session: AsyncSession = Depends(get_session)
):
    await ensure_unique(session, Account, Account.username, data.new_username, "Username already taken by another user",
                        exclude_id=account.id)
    account.username = data.new_username
    await commit_or_conflict(session, "Username already taken by another user")
    return {"message": "Username updated successfully", "new_username": data.new_username}


@router.post("/update-password", response_model=Token)
async def update_password(
    data: PasswordUpdateRequest,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    audit: AuditService = Depends(get_audit),
):
    if not await verify_password(data.old_password, account.password_hash):
        raise conflict("Incorrect old password")
    account.password_hash = await hash_password(data.new_password)
    await audit.add_and_commit(session, request, account, "password_changed", target_type="account", target_id=account.id)
    await tokens.revoke_all(account.id)
    pair = await tokens.issue_pair(account.id)
    return Token(access_token=pair.access_token, refresh_token=pair.refresh_token)


@router.post("/update-email", response_model=Token)
async def update_email(
    data: EmailUpdateRequest,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
):
    if not await verify_password(data.password, account.password_hash):
        raise conflict("Incorrect password")
    await ensure_unique(session, Account, Account.email, str(data.new_email), "Email already in use by another user",
                        exclude_id=account.id)
    account.email = str(data.new_email)
    await commit_or_conflict(session, "Email already in use by another user")
    return Token(access_token=tokens.issue(account.id))


@router.post("/delete-account")
async def delete_account(
    data: AccountDeleteRequest,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    if not await verify_password(data.password, account.password_hash):
        raise conflict("Incorrect password")
    account_id = account.id
    audit.add(session, request, account, "account_deleted", target_type="account", target_id=account_id, self_service=True)
    outbox.emit(session, "forget_user", 0, user_id=account_id)
    await session.delete(account)
    await session.commit()
    await queues.forget_user(account_id)
    await tokens.revoke_all(account_id)
    return {"message": "Account deleted successfully"}


@router.post("/queue/add")
async def queue_add(
    data: QueueAddRequest,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    hub: RealtimeHub = Depends(get_hub),
    redis: Redis = Depends(get_redis),
):
    async def action():
        result = await queues.add(data.hospital_id, data.doctor_id, data.room_number, account.id)
        if result is None:
            raise conflict("User already in queue")
        outbox.emit(
            session, "add", data.hospital_id, doctor_id=data.doctor_id, room_number=data.room_number,
            user_id=account.id, queue_id=result["queue_id"],
        )
        await session.commit()
        await hub.publish(
            data.hospital_id,
            data.doctor_id,
            events.queue_added(
                queue_id=result["queue_id"], user_id=account.id, username=account.username,
                room=data.room_number, length=result["queue_length"],
            ),
        )
        return {"message": "Added to queue successfully", **result}

    return await Idempotency.for_request(redis, request, account.id, "queue_add").run(action)


@router.get("/queue/position", response_model=QueuePositionResponse)
async def queue_position(
    hospital_id: int,
    doctor_id: int,
    room_number: int,
    account: Account = Depends(authorize),
    queues: QueueService = Depends(get_queues),
):
    info = await queues.position(hospital_id, doctor_id, room_number, account.id)
    if info["position"] == -1:
        raise not_found("User in queue")
    return info


@router.post("/queue/remove")
async def queue_remove(
    data: QueueRemoveRequest,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    hub: RealtimeHub = Depends(get_hub),
):
    if not await queues.remove(data.hospital_id, data.doctor_id, data.room_number, account.id):
        raise not_found("User in queue")
    outbox.emit(
        session, "remove", data.hospital_id, doctor_id=data.doctor_id, room_number=data.room_number, user_id=account.id
    )
    await session.commit()
    await hub.publish(
        data.hospital_id,
        data.doctor_id,
        events.queue_removed(user_id=account.id, username=account.username, room=data.room_number),
    )
    return {"message": "Removed from queue successfully"}
