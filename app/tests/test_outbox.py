import pytest

from hospital import outbox
from hospital.queues import QueueService
from tests.helpers import make_world, register, auth


async def _state(client):
    async with client.app.state.sessionmaker() as session:
        return await outbox.expected_state(session)


async def test_outbox_matches_redis_after_normal_activity(client):
    w = await make_world(client)
    await register(client, "second")
    second = await auth(client, "second")
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    await client.post("/user/queue/add", json=w["body"], headers=second)
    await client.post("/staff/queue/remove_first", json={**w["body"], "visit_notes": "n"}, headers=w["doctor"])
    async with client.app.state.sessionmaker() as session:
        assert await outbox.reconcile(session, client.app.state.queues) == []
    state = await _state(client)
    assert [list(v) for v in state.values()] == [[4]]  # залишився лише другий пацієнт (id=4)


async def test_reconcile_detects_and_rebuild_repairs_lost_redis(client, redis):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    queues: QueueService = client.app.state.queues
    await redis.flushall()  # імітація втрати Redis
    async with client.app.state.sessionmaker() as session:
        problems = await outbox.reconcile(session, queues)
        assert problems and "missing in Redis" in problems[0]
        assert await outbox.rebuild(session, queues) == 1
        assert await outbox.reconcile(session, queues) == []
    # порядок і queue_id збережені, нові записи не перетинаються з відновленими
    pos = await client.get("/user/queue/position", params=w["body"], headers=w["patient"])
    assert pos.json()["position"] == 1
    await _register_and_join(client, w)
    full = await queues.full(w["hospital_id"], w["doctor_id"], 1)
    assert [i["position"] for i in full] == [1, 2] and full[1]["queue_id"] > full[0]["queue_id"]


async def _register_and_join(client, w):
    await register(client, "later")
    later = await auth(client, "later")
    assert (await client.post("/user/queue/add", json=w["body"], headers=later)).status_code == 200


async def test_rebuild_refuses_to_overwrite_without_force(client):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    async with client.app.state.sessionmaker() as session:
        with pytest.raises(RuntimeError):
            await outbox.rebuild(session, client.app.state.queues)


async def test_clear_events_are_replayed(client):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    await client.request(
        "DELETE", "/admin/hospitals/remove", json={"hospital_id": w["hospital_id"]}, headers=w["admin"]
    )
    assert await _state(client) == {}
