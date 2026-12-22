import asyncio

import pytest_asyncio

from hospital.realtime import RealtimeHub


class FakeSocket:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


@pytest_asyncio.fixture
async def hub(redis):
    hub = RealtimeHub(redis)
    await hub.start()
    yield hub
    await hub.stop()


async def wait_for(predicate, timeout=5.0):
    end = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < end:
        if predicate():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


async def test_live_delivery_with_event_ids(hub):
    ws = FakeSocket()
    await hub.register(ws, 1, 2)
    first = await hub.publish(1, 2, {"type": "a"})
    await wait_for(lambda: len(ws.sent) == 1)
    assert ws.sent[0]["type"] == "a" and ws.sent[0]["event_id"] == first


async def test_reconnect_replays_missed_events_without_duplicates(hub):
    ws = FakeSocket()
    key = await hub.register(ws, 1, 2)
    e1 = await hub.publish(1, 2, {"n": 1})
    await wait_for(lambda: len(ws.sent) == 1)
    hub.disconnect(ws, key)  # обрив зв'язку

    e2 = await hub.publish(1, 2, {"n": 2})
    e3 = await hub.publish(1, 2, {"n": 3})  # події, пропущені клієнтом

    again = FakeSocket()
    await hub.register(again, 1, 2, last_event_id=e1)
    assert [m["n"] for m in again.sent] == [2, 3]
    assert [m["event_id"] for m in again.sent] == [e2, e3]

    e4 = await hub.publish(1, 2, {"n": 4})
    await wait_for(lambda: len(again.sent) == 3)
    await asyncio.sleep(0.3)
    assert [m["n"] for m in again.sent] == [2, 3, 4] and again.sent[-1]["event_id"] == e4  # без дублікатів


async def test_new_socket_without_last_id_gets_only_new_events(hub):
    await hub.publish(1, 2, {"n": "old"})
    ws = FakeSocket()
    await hub.register(ws, 1, 2)
    await hub.publish(1, 2, {"n": "new"})
    await wait_for(lambda: len(ws.sent) == 1)
    assert ws.sent[0]["n"] == "new"


async def test_invalid_last_event_id_is_ignored(hub):
    ws = FakeSocket()
    await hub.register(ws, 1, 2, last_event_id="garbage")
    await hub.publish(1, 2, {"n": 1})
    await wait_for(lambda: len(ws.sent) == 1)


async def test_streams_are_per_doctor(hub):
    a, b = FakeSocket(), FakeSocket()
    await hub.register(a, 1, 2)
    await hub.register(b, 1, 3)
    await hub.publish(1, 3, {"n": "for-b"})
    await wait_for(lambda: len(b.sent) == 1)
    await asyncio.sleep(0.3)
    assert a.sent == []


async def test_stream_is_trimmed(hub, redis):
    for i in range(1300):
        await hub.publish(5, 5, {"i": i})
    assert await redis.xlen("events:5:5") < 1300  # потік обрізається (approximate trimming)
