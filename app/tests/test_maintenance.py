from sqlalchemy import func, select

from hospital import outbox
from hospital.models import QueueEvent
from tests.helpers import auth, make_world, register


async def _count_events(client):
    async with client.app.state.sessionmaker() as session:
        return await session.scalar(select(func.count()).select_from(QueueEvent))


async def test_compact_preserves_state_and_shrinks_history(client):
    w = await make_world(client)
    # багато додавань і виходів: історія довга, стан короткий
    for i in range(4):
        await register(client, f"user{i}")
        headers = await auth(client, f"user{i}")
        await client.post("/user/queue/add", json=w["body"], headers=headers)
        if i < 3:
            await client.post("/user/queue/remove", json=w["body"], headers=headers)
    async with client.app.state.sessionmaker() as session:
        before = await outbox.expected_state(session)
    events_before = await _count_events(client)
    assert events_before >= 7

    async with client.app.state.sessionmaker() as session:
        removed, kept = await outbox.compact(session)
    assert removed == events_before and kept == 1
    async with client.app.state.sessionmaker() as session:
        assert await outbox.expected_state(session) == before
        assert await outbox.reconcile(session, client.app.state.queues) == []
    # нові події після стискання застосовуються як зазвичай
    headers = await auth(client, "patient")
    assert (await client.post("/user/queue/add", json=w["body"], headers=headers)).status_code == 200
    async with client.app.state.sessionmaker() as session:
        assert await outbox.reconcile(session, client.app.state.queues) == []


async def test_compact_on_empty_outbox(client):
    async with client.app.state.sessionmaker() as session:
        assert await outbox.compact(session) == (0, 0)


async def test_scheduled_reconcile_reports_and_optionally_fixes(client, redis):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    maintenance = client.app.state.maintenance
    assert await maintenance.reconcile_once() == []

    await redis.flushall()  # втрата Redis
    problems = await maintenance.reconcile_once()
    assert problems and "missing in Redis" in problems[0]

    maintenance._s.reconcile_autofix = True
    assert await maintenance.reconcile_once()  # виявлено й виправлено
    maintenance._s.reconcile_autofix = False
    assert await maintenance.reconcile_once() == []


async def test_single_leader_per_interval(client):
    m = client.app.state.maintenance
    assert await m._leader("reconcile-test", 30) is True
    assert await m._leader("reconcile-test", 30) is False  # друга репліка пропускає цикл
