import json
from typing import Any, Awaitable, Callable, Optional

from fastapi import Request
from redis.asyncio import Redis

from .common.errors import conflict

TTL_SECONDS = 24 * 3600
LOCK_SECONDS = 30
HEADER = "idempotency-key"


class Idempotency:
    """Повторний запит з тим самим `Idempotency-Key` повертає збережену відповідь, а не виконується вдруге."""

    def __init__(self, redis: Redis, scope: str):
        self._r = redis
        self._scope = scope
        self._key: Optional[str] = None

    @classmethod
    def for_request(cls, redis: Redis, request: Request, account_id: int, route: str) -> "Idempotency":
        self = cls(redis, f"{account_id}:{route}")
        raw = request.headers.get(HEADER)
        if raw:
            if not (8 <= len(raw) <= 128):
                raise conflict("Idempotency-Key must be 8..128 characters")
            self._key = f"idem:{self._scope}:{raw}"
        return self

    async def run(self, action: Callable[[], Awaitable[Any]]) -> Any:
        """Виконує `action` один раз на ключ: повтор повертає збережену відповідь; при помилці ключ звільняється."""
        if (replay := await self.begin()) is not None:
            return replay
        try:
            response = await action()
        except BaseException:
            await self.abort()
            raise
        await self.finish(response)
        return response

    async def begin(self) -> Optional[Any]:
        """Повертає збережену відповідь, якщо ключ уже виконано; інакше захоплює ключ і повертає None."""
        if self._key is None:
            return None
        if await self._r.set(self._key, "pending", nx=True, ex=LOCK_SECONDS):
            return None
        stored = await self._r.get(self._key)
        if stored is not None and stored != "pending":
            return json.loads(stored)
        raise conflict("A request with this Idempotency-Key is already in progress")

    async def finish(self, response: Any) -> None:
        if self._key is not None:
            await self._r.set(self._key, json.dumps(response), ex=TTL_SECONDS)

    async def abort(self) -> None:
        if self._key is not None:
            await self._r.delete(self._key)
