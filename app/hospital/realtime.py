import asyncio
import json
from typing import Optional

from fastapi import WebSocket
from redis.asyncio import Redis

from .logging import get_logger

log = get_logger()
STREAM_PREFIX = "events:"
STREAM_MAXLEN = 1000  # скільки останніх подій на лікаря лишається для донавантаження пропущеного


def _id_tuple(event_id: str) -> tuple[int, int]:
    ms, _, seq = event_id.partition("-")
    return int(ms), int(seq or 0)


class RealtimeHub:
    """Доставка подій черги в WebSocket через Redis Streams.

    На відміну від Pub/Sub, події зберігаються: клієнт після розриву зв'язку передає `last_event_id` і
    отримує все пропущене (до STREAM_MAXLEN подій на лікаря). Кожна подія має `event_id`; дублікати відсікаються.
    """

    def __init__(self, redis: Redis):
        self._redis = redis
        self._sockets: dict[str, dict[WebSocket, str]] = {}  # ключ -> {сокет: id останньої доставленої події}
        self._cursors: dict[str, str] = {}  # ключ -> позиція читання потоку для цієї репліки
        self._task: asyncio.Task | None = None

    @staticmethod
    def _stream(key: str) -> str:
        return f"{STREAM_PREFIX}{key}"

    async def start(self) -> None:
        self._task = asyncio.create_task(self._listen())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def publish(self, hospital_id: int, doctor_id: int, message: dict) -> str:
        return await self._redis.xadd(
            self._stream(f"{hospital_id}:{doctor_id}"),
            {"data": json.dumps(message)},
            maxlen=STREAM_MAXLEN,
            approximate=True,
        )

    async def register(
        self, ws: WebSocket, hospital_id: int, doctor_id: int, last_event_id: Optional[str] = None
    ) -> str:
        """Додає авторизований сокет; за `last_event_id` спершу доставляє пропущені події."""
        key = f"{hospital_id}:{doctor_id}"
        stream = self._stream(key)
        if last_event_id:
            try:
                _id_tuple(last_event_id)
            except ValueError:
                last_event_id = None
        delivered = last_event_id
        if last_event_id:
            for event_id, fields in await self._redis.xrange(stream, min=f"({last_event_id}", max="+"):
                await ws.send_json({"event_id": event_id, **json.loads(fields["data"])})
                delivered = event_id
        else:
            latest = await self._redis.xrevrange(stream, count=1)
            delivered = latest[0][0] if latest else "0-0"
        self._sockets.setdefault(key, {})[ws] = delivered
        self._cursors.setdefault(key, delivered)
        return key

    def disconnect(self, ws: WebSocket, key: str) -> None:
        sockets = self._sockets.get(key)
        if sockets is not None:
            sockets.pop(ws, None)
            if not sockets:
                self._sockets.pop(key, None)
                self._cursors.pop(key, None)

    async def _deliver(self, key: str, event_id: str, raw: str) -> None:
        payload = {"event_id": event_id, **json.loads(raw)}
        for ws, last in list(self._sockets.get(key, {}).items()):
            if _id_tuple(event_id) <= _id_tuple(last):
                continue  # уже доставлено під час донавантаження
            try:
                await ws.send_json(payload)
                self._sockets[key][ws] = event_id
            except Exception:
                self.disconnect(ws, key)

    async def _listen(self) -> None:
        while True:
            if not self._cursors:
                await asyncio.sleep(0.1)
                continue
            try:
                streams = {self._stream(k): c for k, c in self._cursors.items()}
                result = await self._redis.xread(streams, count=100, block=1000)
                for stream, entries in result or []:
                    key = stream.removeprefix(STREAM_PREFIX)
                    for event_id, fields in entries:
                        if key in self._cursors:
                            self._cursors[key] = event_id
                        await self._deliver(key, event_id, fields["data"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # обрив Redis чи Sentinel-перемикання: чекаємо й читаємо далі з тієї ж позиції
                log.warning("stream_reconnect", error=str(exc))
                await asyncio.sleep(1)
