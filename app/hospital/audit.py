from typing import Any, Optional

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .logging import get_logger
from .models import Account, AuditLog

log = get_logger("audit")


def _ip(request: Optional[Request]) -> Optional[str]:
    return request.client.host if request is not None and request.client else None


class AuditService:
    """Журнал дій. `add` пише в транзакцію виклику (атомарно з дією), `record` у власну транзакцію
    (для подій, після яких основна транзакція не комітиться: невдалий вхід тощо)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]):
        self._sessionmaker = sessionmaker

    @staticmethod
    def _row(request, actor, action, target_type, target_id, hospital_id, details) -> AuditLog:
        actor_id = actor.id if isinstance(actor, Account) else actor
        return AuditLog(
            actor_id=actor_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            hospital_id=hospital_id,
            ip=_ip(request),
            details=details,
        )

    def add(
        self,
        session: AsyncSession,
        request: Optional[Request],
        actor: Account | int | None,
        action: str,
        *,
        target_type: Optional[str] = None,
        target_id: Optional[int] = None,
        hospital_id: Optional[int] = None,
        **details: Any,
    ) -> None:
        session.add(self._row(request, actor, action, target_type, target_id, hospital_id, details))
        log.info("audit", action=action, actor_id=getattr(actor, "id", actor), target_id=target_id)

    async def add_and_commit(self, session: AsyncSession, request: Optional[Request], actor, action: str, **kw: Any) -> None:
        """Запис аудиту й негайне збереження транзакції (для операцій читання та дій без інших змін)."""
        self.add(session, request, actor, action, **kw)
        await session.commit()

    async def record(
        self,
        request: Optional[Request],
        actor: Account | int | None,
        action: str,
        *,
        target_type: Optional[str] = None,
        target_id: Optional[int] = None,
        hospital_id: Optional[int] = None,
        **details: Any,
    ) -> None:
        async with self._sessionmaker() as session:
            session.add(self._row(request, actor, action, target_type, target_id, hospital_id, details))
            await session.commit()
        log.info("audit", action=action, actor_id=getattr(actor, "id", actor), target_id=target_id)
