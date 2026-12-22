from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import outbox
from ..audit import AuditService
from ..common.access import (
    can_access_hospital,
    staff_in_scope,
    is_superadmin,
    require_hospital_access,
    require_superadmin,
)
from ..common.accounts import create_account
from ..common.db import commit_or_conflict, get_or_404, one_or_404
from ..common.errors import conflict, forbidden, not_found
from ..common.events import room_state
from ..common.routes import add_profile_routes
from ..deps import authorize, get_audit, get_queues, get_session, get_settings_dep, get_tokens
from ..models import Account, AuditLog, Hospital
from ..queues import QueueService
from ..schemas import (
    AdminAddRequest,
    AdminDeleteRequest,
    HospitalAddRequest,
    HospitalRemoveRequest,
    HospitalResponse,
    RoomStatusUpdateRequest,
    StaffAddRequest,
    StaffRemoveRequest,
    StaffUpdateRequest,
    UserResponse,
)
from ..security import TokenService, hash_password, verify_password
from ..settings import Settings

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(authorize)])
add_profile_routes(router)


# ------------------------------------------------------------------ адміністратори
@router.post("/admins/add", status_code=status.HTTP_201_CREATED)
async def add_admin(
    data: AdminAddRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    audit: AuditService = Depends(get_audit),
):
    """Створює адміністратора (hospital_id=None - суперадмін). Лише для суперадміна."""
    require_superadmin(admin)
    if data.hospital_id is not None:
        await get_or_404(session, Hospital, data.hospital_id, "Hospital")
    created = await create_account(session, data, "admin", data.hospital_id)
    audit.add(session, request, admin, "admin_created", target_type="account", target_id=created.id,
              hospital_id=data.hospital_id)
    await commit_or_conflict(session, "Email or username already registered")
    return {"message": "Admin created", "admin_id": created.id}


@router.post("/delete")
async def delete_account(
    data: AdminDeleteRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    if not await verify_password(data.password, admin.password_hash):
        raise forbidden("Password confirmation failed")
    target = await one_or_404(session, select(Account).where(Account.email == str(data.email)), "Account")
    if target.role == "admin":
        raise conflict("Cannot delete admin accounts")
    if not (is_superadmin(admin) or can_access_hospital(admin, target.hospital_id)):
        raise forbidden("No access to this account")
    target_id, hospital_id, role = target.id, target.hospital_id, target.role
    audit.add(session, request, admin, "account_deleted", target_type="account", target_id=target_id,
              hospital_id=hospital_id, role=role)
    outbox.emit(session, "forget_user", 0, user_id=target_id)
    if role == "staff" and hospital_id:
        outbox.emit(session, "clear_doctor", hospital_id, doctor_id=target_id)
    await session.delete(target)
    await session.commit()
    if role == "staff" and hospital_id:
        await queues.clear_doctor(hospital_id, target_id)
    await queues.forget_user(target_id)
    await tokens.revoke_all(target_id)
    return {"message": f"Account {data.email} deleted successfully"}


# ------------------------------------------------------------------ лікарні
@router.post("/hospitals/add", status_code=status.HTTP_201_CREATED)
async def add_hospital(
    data: HospitalAddRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    audit: AuditService = Depends(get_audit),
):
    require_superadmin(admin)
    hospital = Hospital(name=data.name, address=data.address, metadata_=data.metadata or {})
    session.add(hospital)
    await session.flush()
    audit.add(session, request, admin, "hospital_added", target_type="hospital", target_id=hospital.id,
              hospital_id=hospital.id)
    await commit_or_conflict(session, "Hospital with this name already exists")
    return {"message": "Hospital added successfully", "hospital_id": hospital.id}


@router.delete("/hospitals/remove")
async def remove_hospital(
    data: HospitalRemoveRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    require_superadmin(admin)
    hospital = await get_or_404(session, Hospital, data.hospital_id, "Hospital")
    name = hospital.name
    for account in (await session.scalars(select(Account).where(Account.hospital_id == data.hospital_id))).all():
        account.hospital_id = account.position = account.hired_at = account.fired_at = None
    audit.add(session, request, admin, "hospital_removed", target_type="hospital", target_id=data.hospital_id,
              hospital_id=data.hospital_id, name=name)
    outbox.emit(session, "clear_hospital", data.hospital_id)
    await session.delete(hospital)
    await session.commit()
    await queues.clear_hospital(data.hospital_id)
    return {"message": f"Hospital {name} removed successfully"}


@router.get("/hospitals/list", response_model=list[HospitalResponse])
async def list_hospitals(admin: Account = Depends(authorize), session: AsyncSession = Depends(get_session)):
    stmt = select(Hospital).order_by(Hospital.name)
    if not is_superadmin(admin):
        stmt = stmt.where(Hospital.id == admin.hospital_id)
    hospitals = (await session.scalars(stmt)).all()
    return [HospitalResponse(id=h.id, name=h.name, address=h.address, metadata=h.metadata_ or {}) for h in hospitals]


# ------------------------------------------------------------------ персонал
@router.post("/staff/add", status_code=status.HTTP_201_CREATED)
async def add_staff(
    data: StaffAddRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    audit: AuditService = Depends(get_audit),
):
    require_hospital_access(admin, data.hospital_id)
    await get_or_404(session, Hospital, data.hospital_id, "Hospital")
    existing = await session.scalar(
        select(Account).where(or_(Account.email == str(data.email), Account.username == data.username))
    )
    now = datetime.now(timezone.utc)
    if existing:
        if existing.role == "admin":
            raise conflict("Cannot assign admin as staff")
        existing.role, existing.hospital_id, existing.position = "staff", data.hospital_id, data.position
        existing.hired_at, existing.fired_at = now, None
        staff = existing
    else:
        staff = Account(
            username=data.username,
            email=str(data.email),
            password_hash=await hash_password(data.password),
            role="staff",
            hospital_id=data.hospital_id,
            position=data.position,
            hired_at=now,
        )
        session.add(staff)
        await session.flush()
    await audit.add_and_commit(session, request, admin, "staff_added", target_type="account", target_id=staff.id,
                               hospital_id=data.hospital_id, promoted=existing is not None)
    return {"message": "Staff added successfully", "staff_id": staff.id}


@router.get("/staff/list")
async def list_staff(admin: Account = Depends(authorize), session: AsyncSession = Depends(get_session)):
    stmt = select(Account).where(Account.role == "staff").order_by(Account.username)
    if not is_superadmin(admin):
        stmt = stmt.where(Account.hospital_id == admin.hospital_id)
    return [UserResponse.model_validate(s) for s in (await session.scalars(stmt)).all()]


@router.get("/hospitals/{hospital_id}/staff")
async def list_hospital_staff(
    hospital_id: int, admin: Account = Depends(authorize), session: AsyncSession = Depends(get_session)
):
    require_hospital_access(admin, hospital_id)
    await get_or_404(session, Hospital, hospital_id, "Hospital")
    staff = (
        await session.scalars(
            select(Account).where(Account.hospital_id == hospital_id, Account.role == "staff").order_by(Account.username)
        )
    ).all()
    return [UserResponse.model_validate(s) for s in staff]


@router.delete("/staff/remove")
async def remove_staff(
    data: StaffRemoveRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    tokens: TokenService = Depends(get_tokens),
    audit: AuditService = Depends(get_audit),
):
    staff = await staff_in_scope(session, admin, data.staff_id)
    username, hospital_id = staff.username, staff.hospital_id
    audit.add(session, request, admin, "staff_removed", target_type="account", target_id=data.staff_id,
              hospital_id=hospital_id)
    if hospital_id:
        outbox.emit(session, "clear_doctor", hospital_id, doctor_id=data.staff_id)
    await session.delete(staff)
    await session.commit()
    if hospital_id:
        await queues.clear_doctor(hospital_id, data.staff_id)
    await tokens.revoke_all(data.staff_id)
    return {"message": f"Staff member {username} removed successfully"}


@router.get("/staff/{staff_id}", response_model=UserResponse)
async def get_staff(staff_id: int, admin: Account = Depends(authorize), session: AsyncSession = Depends(get_session)):
    return await staff_in_scope(session, admin, staff_id)


@router.put("/staff/{staff_id}")
async def update_staff(
    staff_id: int,
    data: StaffUpdateRequest,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    tokens: TokenService = Depends(get_tokens),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    staff = await staff_in_scope(session, admin, staff_id)
    old_hospital = staff.hospital_id
    if data.hospital_id is not None:
        require_hospital_access(admin, data.hospital_id)
        await get_or_404(session, Hospital, data.hospital_id, "Hospital")
        staff.hospital_id = data.hospital_id
    if data.position is not None:
        staff.position = data.position
    if data.fired_at is not None:
        staff.fired_at = data.fired_at
    left_hospital = bool(old_hospital) and (staff.hospital_id != old_hospital or staff.fired_at is not None)
    if left_hospital:
        outbox.emit(session, "clear_doctor", old_hospital, doctor_id=staff_id)
    audit.add(session, request, admin, "staff_updated", target_type="account", target_id=staff_id,
              hospital_id=staff.hospital_id, fired=data.fired_at is not None, moved=data.hospital_id is not None)
    await session.commit()
    if left_hospital:
        await queues.clear_doctor(old_hospital, staff_id)
    if staff.fired_at is not None:
        await tokens.revoke_all(staff_id)
    return {"message": "Staff updated successfully"}


# ------------------------------------------------------------------ кабінети та черги
@router.put("/room/status")
async def update_room_status(
    data: RoomStatusUpdateRequest,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
):
    require_hospital_access(admin, data.hospital_id)
    doctor = await session.scalar(
        select(Account.id).where(
            Account.id == data.doctor_id, Account.hospital_id == data.hospital_id, Account.role == "staff"
        )
    )
    if doctor is None:
        raise not_found("Doctor in this hospital")
    await queues.set_room_status(data.hospital_id, data.doctor_id, data.room_number, data.is_active, data.reason)
    return {"message": "Room status updated successfully by admin"}


@router.get("/rooms/status")
async def rooms_status(
    hospital_id: int,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    settings: Settings = Depends(get_settings_dep),
):
    require_hospital_access(admin, hospital_id)
    await get_or_404(session, Hospital, hospital_id, "Hospital")
    doctors = (
        await session.scalars(
            select(Account.id).where(
                Account.hospital_id == hospital_id, Account.role == "staff", Account.fired_at.is_(None)
            )
        )
    ).all()
    overrides = await queues.room_statuses(hospital_id)
    return [
        {"doctor_id": d, "room_number": r, **room_state(overrides, d, r)}
        for d in sorted(doctors)
        for r in range(1, settings.rooms_per_doctor + 1)
    ]


@router.get("/doctor/{doctor_id}/rooms")
async def doctor_rooms(
    doctor_id: int,
    hospital_id: int,
    admin: Account = Depends(authorize),
    queues: QueueService = Depends(get_queues),
    settings: Settings = Depends(get_settings_dep),
):
    require_hospital_access(admin, hospital_id)
    overrides = await queues.room_statuses(hospital_id)
    return [{"room_number": r, **room_state(overrides, doctor_id, r)} for r in range(1, settings.rooms_per_doctor + 1)]


@router.get("/queue/user/{queue_id}")
async def queue_user(
    queue_id: int,
    hospital_id: int,
    doctor_id: int,
    room_number: int,
    request: Request,
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    require_hospital_access(admin, hospital_id)
    record = await queues.record_by_id(hospital_id, doctor_id, room_number, queue_id)
    if record is None:
        raise not_found("Queue record")
    user = await get_or_404(session, Account, record["user_id"], "User")
    position = (await queues.position(hospital_id, doctor_id, room_number, user.id))["position"]
    await audit.add_and_commit(session, request, admin, "queue_user_read", target_type="account", target_id=user.id,
                               hospital_id=hospital_id)
    return {
        "queue_id": queue_id,
        "user_id": user.id,
        "username": user.username,
        "email": user.email,
        "position": position,
        "created_at": record["created_at"],
    }


# ------------------------------------------------------------------ аудит
@router.get("/audit")
async def read_audit(
    admin: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    action: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
):
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(limit)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if not is_superadmin(admin):
        stmt = stmt.where(AuditLog.hospital_id == admin.hospital_id)
    rows = (await session.scalars(stmt)).all()
    return [
        {
            "id": r.id, "ts": r.ts, "actor_id": r.actor_id, "action": r.action, "target_type": r.target_type,
            "target_id": r.target_id, "hospital_id": r.hospital_id, "ip": r.ip, "details": r.details,
        }
        for r in rows
    ]
