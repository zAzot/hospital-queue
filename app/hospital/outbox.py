"""Outbox подій черги в Postgres: джерело для відновлення та звірки черг у Redis."""
from collections import defaultdict
from datetime import datetime
from typing import Optional

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .models import QueueEvent
from .queues import QueueService

State = dict[tuple[int, int, int], dict[int, tuple[int, str]]]  # (h,d,r) -> {user_id: (seq, ts)}


def emit(
    session: AsyncSession,
    type_: str,
    hospital_id: int,
    *,
    doctor_id: Optional[int] = None,
    room_number: Optional[int] = None,
    user_id: Optional[int] = None,
    queue_id: Optional[int] = None,
) -> None:
    """Додає подію в поточну транзакцію (комітить викликач)."""
    session.add(
        QueueEvent(
            type=type_,
            hospital_id=hospital_id,
            doctor_id=doctor_id,
            room_number=room_number,
            user_id=user_id,
            queue_id=queue_id,
        )
    )


async def expected_state(session: AsyncSession) -> State:
    state: State = defaultdict(dict)
    rows = (await session.scalars(select(QueueEvent).order_by(QueueEvent.id))).all()
    for e in rows:
        h, d, r, u = e.hospital_id, e.doctor_id, e.room_number, e.user_id
        if e.type == "add":
            if not any(u in room for (hh, _, _), room in state.items() if hh == h):
                state[(h, d, r)][u] = (e.queue_id, e.ts.isoformat())
        elif e.type in ("remove", "complete"):
            state[(h, d, r)].pop(u, None)
        elif e.type == "clear_doctor":
            for key in [k for k in state if k[0] == h and k[1] == d]:
                state[key].clear()
        elif e.type == "clear_hospital":
            for key in [k for k in state if k[0] == h]:
                state[key].clear()
        elif e.type == "forget_user":
            for room in state.values():
                room.pop(u, None)
    return {k: v for k, v in state.items() if v}


async def rebuild(session: AsyncSession, queues: QueueService, *, force: bool = False) -> int:
    """Відтворює черги в Redis з outbox. Без force відмовляється, якщо в Redis уже є черги."""
    if not force and [k async for k in queues.queue_keys()]:
        raise RuntimeError("Redis already contains queues; use force=True to overwrite")
    state = await expected_state(session)
    max_seq = 0
    restored = 0
    for (h, d, r), users in state.items():
        for user_id, (seq, ts) in users.items():
            await queues.restore(h, d, r, {"user_id": user_id, "queue_id": seq, "created_at": ts})
            max_seq = max(max_seq, seq)
            restored += 1
    await queues.raise_seq_floor(max_seq)
    return restored


async def reconcile(session: AsyncSession, queues: QueueService) -> list[str]:
    """Повертає список розбіжностей між outbox (очікуваний стан) та Redis (фактичний)."""
    expected = await expected_state(session)
    actual: State = {}
    async for h, d, r in queues.queue_keys():
        items = await queues.full(h, d, r)
        if items:
            actual[(h, d, r)] = {i["user_id"]: (i["queue_id"], i["created_at"]) for i in items}
    problems = []
    for key in sorted(set(expected) | set(actual)):
        exp = set(expected.get(key, {}))
        act = set(actual.get(key, {}))
        if exp - act:
            problems.append(f"{key}: missing in Redis {sorted(exp - act)}")
        if act - exp:
            problems.append(f"{key}: unexpected in Redis {sorted(act - exp)}")
    return problems

async def compact(session: AsyncSession) -> tuple[int, int]:
    """Замінює всю історію подій знімком поточного стану (по одній події `add` на запис черги).

    Повертає (видалено подій, лишилось подій). Стан після стискання тотожний (`expected_state` не змінюється),
    тому rebuild/reconcile працюють як і раніше, а таблиця більше не росте безмежно.
    """
    if session.bind.dialect.name == "postgresql":
        await session.execute(text("LOCK TABLE queue_events IN EXCLUSIVE MODE"))  # без конкурентних вставок
    state = await expected_state(session)
    max_id = await session.scalar(select(QueueEvent.id).order_by(QueueEvent.id.desc()).limit(1))
    if max_id is None:
        return 0, 0
    removed = (await session.execute(delete(QueueEvent).where(QueueEvent.id <= max_id))).rowcount
    kept = 0
    for (h, d, r), users in state.items():
        for user_id, (seq, ts) in sorted(users.items(), key=lambda kv: kv[1][0]):
            session.add(
                QueueEvent(
                    type="add", hospital_id=h, doctor_id=d, room_number=r, user_id=user_id, queue_id=seq,
                    ts=datetime.fromisoformat(ts),
                )
            )
            kept += 1
    await session.commit()
    return removed, kept
