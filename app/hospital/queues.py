import json
from datetime import datetime, timezone
from typing import Optional

from redis.asyncio import Redis


def _qkey(h: int, d: int, r: int) -> str:
    return f"q:{h}:{d}:{r}"


def _users_key(h: int) -> str:
    return f"qusers:{h}"


def _rooms_key(h: int) -> str:
    return f"rooms:{h}"


class QueueService:
    """Черги та статуси кабінетів у Redis (замість SQLite-файлів Queue-DB).

    q:{h}:{d}:{r}  - sorted set: member=user_id, score=глобальний порядковий номер (він же queue_id)
    qusers:{h}     - hash: user_id -> {"d","r","seq","ts"}; HSETNX гарантує один запис на пацієнта
    rooms:{h}      - hash: "{d}:{r}" -> {"is_active","reason","updated_at"}; відсутній запис = активний
    """

    def __init__(self, redis: Redis, avg_visit_minutes: int = 15):
        self._r = redis
        self.avg_visit_minutes = avg_visit_minutes

    async def add(self, h: int, d: int, r: int, user_id: int) -> Optional[dict]:
        seq = await self._r.incr("qseq")
        entry = {"d": d, "r": r, "seq": seq, "ts": datetime.now(timezone.utc).isoformat()}
        if not await self._r.hsetnx(_users_key(h), user_id, json.dumps(entry)):
            return None
        try:
            await self._r.zadd(_qkey(h, d, r), {str(user_id): seq})
        except Exception:
            await self._r.hdel(_users_key(h), user_id)
            raise
        return {"queue_id": seq, "queue_length": await self._r.zcard(_qkey(h, d, r))}

    async def remove(self, h: int, d: int, r: int, user_id: int) -> bool:
        removed = await self._r.zrem(_qkey(h, d, r), str(user_id))
        if removed:
            await self._r.hdel(_users_key(h), user_id)
        return bool(removed)

    async def position(self, h: int, d: int, r: int, user_id: int) -> dict:
        rank = await self._r.zrank(_qkey(h, d, r), str(user_id))
        if rank is None:
            return {"position": -1, "queue_length": 0, "estimated_wait_minutes": 0}
        position = rank + 1
        return {
            "position": position,
            "queue_length": await self._r.zcard(_qkey(h, d, r)),
            "estimated_wait_minutes": position * self.avg_visit_minutes,
        }

    async def full(self, h: int, d: int, r: int) -> list[dict]:
        members = await self._r.zrange(_qkey(h, d, r), 0, -1, withscores=True)
        if not members:
            return []
        user_ids = [m for m, _ in members]
        raw = await self._r.hmget(_users_key(h), user_ids)
        result = []
        for idx, ((user_id, seq), meta) in enumerate(zip(members, raw), start=1):
            result.append(
                {
                    "queue_id": int(seq),
                    "position": idx,
                    "user_id": int(user_id),
                    "created_at": json.loads(meta)["ts"] if meta else None,
                }
            )
        return result

    async def pop_first(self, h: int, d: int, r: int) -> Optional[dict]:
        popped = await self._r.zpopmin(_qkey(h, d, r), 1)
        if not popped:
            return None
        user_id, seq = popped[0]
        meta = await self._r.hget(_users_key(h), user_id)
        await self._r.hdel(_users_key(h), user_id)
        return {
            "queue_id": int(seq),
            "user_id": int(user_id),
            "created_at": json.loads(meta)["ts"] if meta else None,
        }

    async def restore(self, h: int, d: int, r: int, popped: dict) -> None:
        """Повертає запис, знятий pop_first, на його попереднє місце (компенсація при збої)."""
        entry = {"d": d, "r": r, "seq": popped["queue_id"], "ts": popped["created_at"]}
        await self._r.hset(_users_key(h), popped["user_id"], json.dumps(entry))
        await self._r.zadd(_qkey(h, d, r), {str(popped["user_id"]): popped["queue_id"]})

    async def record_by_id(self, h: int, d: int, r: int, queue_id: int) -> Optional[dict]:
        found = await self._r.zrangebyscore(_qkey(h, d, r), queue_id, queue_id, withscores=True)
        if not found:
            return None
        user_id = found[0][0]
        meta = await self._r.hget(_users_key(h), user_id)
        return {
            "queue_id": queue_id,
            "user_id": int(user_id),
            "created_at": json.loads(meta)["ts"] if meta else None,
        }

    async def set_room_status(self, h: int, d: int, r: int, is_active: bool, reason: str = "") -> None:
        value = {"is_active": is_active, "reason": reason, "updated_at": datetime.now(timezone.utc).isoformat()}
        await self._r.hset(_rooms_key(h), f"{d}:{r}", json.dumps(value))

    async def room_statuses(self, h: int) -> dict[tuple[int, int], dict]:
        raw = await self._r.hgetall(_rooms_key(h))
        result = {}
        for field, value in raw.items():
            d, r = field.split(":")
            result[(int(d), int(r))] = json.loads(value)
        return result

    async def entry_for_user(self, h: int, user_id: int) -> Optional[dict]:
        raw = await self._r.hget(_users_key(h), user_id)
        return json.loads(raw) if raw else None

    async def queue_keys(self):
        async for key in self._r.scan_iter(match="q:*:*:*"):
            _, h, d, r = key.split(":")
            yield int(h), int(d), int(r)

    async def raise_seq_floor(self, seq: int) -> None:
        current = int(await self._r.get("qseq") or 0)
        if seq > current:
            await self._r.set("qseq", seq)

    async def forget_user(self, user_id: int) -> None:
        async for users_key in self._r.scan_iter(match="qusers:*"):
            meta = await self._r.hget(users_key, user_id)
            if meta is None:
                continue
            entry = json.loads(meta)
            hospital_id = int(users_key.split(":")[1])
            await self.remove(hospital_id, entry["d"], entry["r"], user_id)

    async def clear_doctor(self, h: int, d: int) -> None:
        pipe = self._r.pipeline()
        for room in range(1, 6):
            for user_id in await self._r.zrange(_qkey(h, d, room), 0, -1):
                pipe.hdel(_users_key(h), user_id)
            pipe.delete(_qkey(h, d, room))
            pipe.hdel(_rooms_key(h), f"{d}:{room}")
        await pipe.execute()

    async def clear_hospital(self, h: int) -> None:
        keys = [k async for k in self._r.scan_iter(match=f"q:{h}:*")]
        keys += [_users_key(h), _rooms_key(h)]
        await self._r.delete(*keys)
