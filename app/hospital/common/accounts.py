from typing import Optional

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import Account
from ..schemas import UserCreate
from ..security import hash_password
from .errors import conflict


async def create_account(
    session: AsyncSession, data: UserCreate, role: str, hospital_id: Optional[int] = None
) -> Account:
    """Єдине місце створення акаунтів (реєстрація, CLI, /admin/admins/add)."""
    exists = await session.scalar(
        select(Account.id).where(or_(Account.email == str(data.email), Account.username == data.username))
    )
    if exists:
        raise conflict("Email or username already registered")
    account = Account(
        username=data.username,
        email=str(data.email),
        password_hash=await hash_password(data.password),
        role=role,
        hospital_id=hospital_id,
    )
    session.add(account)
    await session.flush()
    return account
