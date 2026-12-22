from typing import Optional

from sqlalchemy import select

from ..models import Account
from .errors import forbidden, not_found


def is_superadmin(account: Account) -> bool:
    return account.role == "admin" and account.hospital_id is None


def can_access_hospital(account: Account, hospital_id: Optional[int]) -> bool:
    """Суперадмін (admin без лікарні) бачить усе; admin лікарні лише свою."""
    if account.role != "admin":
        return account.hospital_id is not None and account.hospital_id == hospital_id
    return is_superadmin(account) or account.hospital_id == hospital_id


def require_hospital_access(account: Account, hospital_id: Optional[int]) -> None:
    if not can_access_hospital(account, hospital_id):
        raise forbidden("No access to this hospital")


def require_superadmin(account: Account) -> None:
    if not is_superadmin(account):
        raise forbidden("Superadmin required")


def require_own_room(account: Account, hospital_id: int, doctor_id: int) -> None:
    if account.hospital_id != hospital_id or account.id != doctor_id:
        raise forbidden("You can only manage your own queues")


async def may_watch_queue(account: Account, hospital_id: int, doctor_id: int, queues) -> bool:
    """Хто може підписатися на події черги лікаря: адміністратор лікарні, сам лікар або пацієнт з його черги."""
    if account.role == "admin":
        return can_access_hospital(account, hospital_id)
    if account.role == "staff":
        return account.hospital_id == hospital_id and account.id == doctor_id
    entry = await queues.entry_for_user(hospital_id, account.id)
    return entry is not None and entry["d"] == doctor_id


async def staff_in_scope(session, admin: Account, staff_id: int) -> Account:
    """Працівник, якого адміністратор має право бачити/змінювати; для чужих повертається 404, а не 403."""
    staff = await session.scalar(select(Account).where(Account.id == staff_id, Account.role == "staff"))
    if staff is None or not can_access_hospital(admin, staff.hospital_id):
        raise not_found("Staff member")
    return staff


def require_assigned_staff(account: Account) -> int:
    if account.hospital_id is None:
        raise forbidden("Staff member is not assigned to a hospital")
    return account.hospital_id
