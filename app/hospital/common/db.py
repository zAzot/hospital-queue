from typing import Any, Type, TypeVar

from typing import Optional

from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import conflict, not_found

T = TypeVar("T")


async def get_or_404(session: AsyncSession, model: Type[T], pk: Any, what: str) -> T:
    obj = await session.get(model, pk)
    if obj is None:
        raise not_found(what)
    return obj


async def one_or_404(session: AsyncSession, stmt: Select, what: str) -> Any:
    obj = await session.scalar(stmt)
    if obj is None:
        raise not_found(what)
    return obj


async def commit_or_conflict(session: AsyncSession, detail: str) -> None:
    """Єдиний спосіб зберегти зміни, що можуть порушити UNIQUE."""
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        raise conflict(detail)

async def ensure_unique(
    session: AsyncSession, model: Type[T], column: Any, value: Any, detail: str, *, exclude_id: Optional[int] = None
) -> None:
    """Піднімає 400, якщо значення колонки вже зайняте іншим записом (exclude_id: власний запис)."""
    stmt = select(model.id).where(column == value)  # type: ignore[attr-defined]
    if exclude_id is not None:
        stmt = stmt.where(model.id != exclude_id)  # type: ignore[attr-defined]
    if await session.scalar(stmt) is not None:
        raise conflict(detail)
