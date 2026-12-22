"""Фонове обслуговування: планова звірка Redis з outbox та стискання outbox.

Задачі виконуються лише на одній репліці за раз (Redis-блокування з TTL), тож зі зростанням кількості реплік
навантаження не множиться.
"""
import asyncio
import time

from prometheus_client import Counter, Gauge
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from . import outbox
from .logging import get_logger
from .queues import QueueService
from .settings import Settings

log = get_logger("maintenance")

MISMATCHES = Gauge("queue_reconcile_mismatches", "Розбіжності між Redis і outbox за останньою звіркою")
RUNS = Counter("queue_reconcile_runs_total", "Кількість виконаних звірок", ["result"])
COMPACTED = Counter("queue_outbox_compacted_events_total", "Подій outbox, прибраних стисканням")


class Maintenance:
    def __init__(
        self, settings: Settings, redis: Redis, sessionmaker: async_sessionmaker[AsyncSession], queues: QueueService
    ):
        self._s = settings
        self._redis = redis
        self._sessionmaker = sessionmaker
        self._queues = queues
        self._task: asyncio.Task | None = None

    async def _leader(self, name: str, ttl: int) -> bool:
        return bool(await self._redis.set(f"maintenance:{name}", 1, nx=True, ex=max(ttl, 1)))

    async def reconcile_once(self) -> list[str]:
        async with self._sessionmaker() as session:
            problems = await outbox.reconcile(session, self._queues)
            if problems and self._s.reconcile_autofix:
                restored = await outbox.rebuild(session, self._queues, force=True)
                log.warning("reconcile_autofix", mismatches=len(problems), restored=restored)
        MISMATCHES.set(len(problems))
        RUNS.labels("mismatch" if problems else "ok").inc()
        if problems:
            log.warning("reconcile_mismatch", count=len(problems), sample=problems[:5])
        return problems

    async def compact_once(self) -> int:
        async with self._sessionmaker() as session:
            removed, kept = await outbox.compact(session)
        COMPACTED.inc(removed)
        log.info("outbox_compacted", removed=removed, kept=kept)
        return removed

    async def _loop(self) -> None:
        last_compact = time.monotonic()
        step = max(min(self._s.reconcile_interval_seconds or 60, 60), 1)
        while True:
            await asyncio.sleep(step)
            try:
                if self._s.reconcile_interval_seconds and await self._leader(
                    "reconcile", self._s.reconcile_interval_seconds - 1
                ):
                    await self.reconcile_once()
                interval = self._s.outbox_compact_interval_seconds
                if interval and time.monotonic() - last_compact >= interval:
                    last_compact = time.monotonic()
                    if await self._leader("compact", interval - 1):
                        await self.compact_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # фонове завдання не повинно падати через тимчасовий збій
                log.error("maintenance_failed", error=str(exc))

    def start(self) -> None:
        if self._s.reconcile_interval_seconds or self._s.outbox_compact_interval_seconds:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
