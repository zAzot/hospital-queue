from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import outbox
from ..audit import AuditService
from ..common import events
from ..common.access import require_assigned_staff, require_own_room
from ..common.errors import not_found
from ..common.routes import add_profile_routes
from ..deps import authorize, get_audit, get_hub, get_queues, get_redis, get_session
from ..idempotency import Idempotency
from ..models import Account, Patient
from ..queues import QueueService
from ..realtime import RealtimeHub
from ..schemas import RoomStatusUpdateRequest, StaffCompleteRequest

router = APIRouter(prefix="/staff", tags=["staff"], dependencies=[Depends(authorize)])
add_profile_routes(router)


@router.put("/room/status")
async def update_room_status(
    data: RoomStatusUpdateRequest, account: Account = Depends(authorize), queues: QueueService = Depends(get_queues)
):
    require_own_room(account, data.hospital_id, data.doctor_id)
    await queues.set_room_status(data.hospital_id, data.doctor_id, data.room_number, data.is_active, data.reason)
    return {"message": "Room status updated successfully"}


@router.get("/room/status")
async def my_room_status(
    room_number: int, account: Account = Depends(authorize), queues: QueueService = Depends(get_queues)
):
    hospital_id = require_assigned_staff(account)
    state = events.room_state(await queues.room_statuses(hospital_id), account.id, room_number)
    return {"room_number": room_number, **state}


@router.get("/queue/all")
async def full_queue(
    room_number: int,
    account: Account = Depends(authorize),
    queues: QueueService = Depends(get_queues),
    session: AsyncSession = Depends(get_session),
):
    hospital_id = require_assigned_staff(account)
    items = await queues.full(hospital_id, account.id, room_number)
    names = {}
    if items:
        rows = await session.execute(select(Account.id, Account.username).where(Account.id.in_([i["user_id"] for i in items])))
        names = dict(rows.all())
    result = [
        {
            **item,
            "username": names.get(item["user_id"], "Unknown"),
            "estimated_wait_minutes": (item["position"] - 1) * queues.avg_visit_minutes,
        }
        for item in items
    ]
    return {"queue": result, "total": len(result)}


async def may_read_history(account: Account, patient: Patient, queues: QueueService) -> bool:
    """Лікар бачить історію пацієнта, лише якщо той зараз у його черзі або вже був на прийомі в його лікарні."""
    if account.hospital_id is None:
        return False
    entry = await queues.entry_for_user(account.hospital_id, patient.account_id)
    if entry is not None and entry["d"] == account.id:
        return True
    return any(v.get("hospital_id") == account.hospital_id for v in (patient.medical_history or []))


@router.get("/patients/{patient_id}/history")
async def patient_history(
    patient_id: int,
    request: Request,
    account: Account = Depends(authorize),
    session: AsyncSession = Depends(get_session),
    queues: QueueService = Depends(get_queues),
    audit: AuditService = Depends(get_audit),
):
    patient = await session.get(Patient, patient_id)
    if patient is None or not await may_read_history(account, patient, queues):
        # Однакова відповідь для «не існує» і «немає доступу», щоб не розкривати наявність пацієнтів.
        await audit.record(request, account, "history_denied", target_type="patient", target_id=patient_id)
        raise not_found("Patient")
    owner = await session.get(Account, patient.account_id)
    await audit.add_and_commit(session, request, account, "history_read", target_type="patient", target_id=patient_id,
                               hospital_id=account.hospital_id)
    return {
        "patient_id": patient_id,
        "username": owner.username if owner else None,
        "email": owner.email if owner else None,
        "history": patient.medical_history or [],
    }


@router.post("/queue/remove_first")
async def complete_visit(
    data: StaffCompleteRequest,
    request: Request,
    account: Account = Depends(authorize),
    queues: QueueService = Depends(get_queues),
    hub: RealtimeHub = Depends(get_hub),
    session: AsyncSession = Depends(get_session),
    redis: Redis = Depends(get_redis),
):
    require_own_room(account, data.hospital_id, data.doctor_id)
    async def action():
        popped = await queues.pop_first(data.hospital_id, data.doctor_id, data.room_number)
        if popped is None:
            raise not_found("Queue entry")
        try:
            patient = await session.scalar(
                select(Patient).where(Patient.account_id == popped["user_id"]).with_for_update()
            )
            if patient is None:
                patient = Patient(account_id=popped["user_id"], medical_history=[])
                session.add(patient)
            visit = {
                "date": datetime.now(timezone.utc).isoformat(),
                "hospital_id": data.hospital_id,
                "doctor_id": data.doctor_id,
                "room_number": data.room_number,
                "notes": data.visit_notes,
                "diagnosis": data.diagnosis,
                "prescription": data.prescription,
            }
            patient.medical_history = [*(patient.medical_history or []), visit]
            outbox.emit(
                session, "complete", data.hospital_id, doctor_id=data.doctor_id, room_number=data.room_number,
                user_id=popped["user_id"], queue_id=popped["queue_id"],
            )
            await session.commit()
        except BaseException:
            await session.rollback()
            await queues.restore(data.hospital_id, data.doctor_id, data.room_number, popped)
            raise
        await hub.publish(
            data.hospital_id,
            data.doctor_id,
            events.queue_completed(hospital_id=data.hospital_id, doctor_id=data.doctor_id, room=data.room_number),
        )
        return {"message": "Appointment completed successfully", "queue_id": popped["queue_id"]}

    return await Idempotency.for_request(redis, request, account.id, "complete_visit").run(action)