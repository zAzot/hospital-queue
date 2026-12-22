import pytest

from hospital.queues import QueueService


@pytest.fixture
def queues(redis):
    return QueueService(redis, avg_visit_minutes=10)


async def test_add_assigns_fifo_positions(queues):
    first = await queues.add(1, 7, 1, 100)
    second = await queues.add(1, 7, 1, 101)
    assert first["queue_length"] == 1 and second["queue_length"] == 2
    assert second["queue_id"] > first["queue_id"]
    assert (await queues.position(1, 7, 1, 101)) == {"position": 2, "queue_length": 2, "estimated_wait_minutes": 20}


async def test_user_cannot_join_twice_in_same_hospital(queues):
    assert await queues.add(1, 7, 1, 100)
    assert await queues.add(1, 7, 2, 100) is None
    assert await queues.add(1, 8, 1, 100) is None
    assert await queues.add(2, 7, 1, 100)  # інша лікарня


async def test_remove_and_rejoin(queues):
    await queues.add(1, 7, 1, 100)
    assert await queues.remove(1, 7, 1, 100)
    assert not await queues.remove(1, 7, 1, 100)
    assert await queues.add(1, 7, 2, 100)


async def test_pop_first_and_restore_keep_order(queues):
    await queues.add(1, 7, 1, 100)
    await queues.add(1, 7, 1, 101)
    popped = await queues.pop_first(1, 7, 1)
    assert popped["user_id"] == 100
    await queues.restore(1, 7, 1, popped)
    assert [i["user_id"] for i in await queues.full(1, 7, 1)] == [100, 101]


async def test_pop_first_on_empty_queue(queues):
    assert await queues.pop_first(1, 7, 1) is None


async def test_record_by_id(queues):
    added = await queues.add(1, 7, 1, 100)
    record = await queues.record_by_id(1, 7, 1, added["queue_id"])
    assert record["user_id"] == 100
    assert await queues.record_by_id(1, 7, 1, 999999) is None


async def test_room_status_overrides(queues):
    await queues.set_room_status(1, 7, 2, False, "lunch")
    statuses = await queues.room_statuses(1)
    assert statuses[(7, 2)]["is_active"] is False and statuses[(7, 2)]["reason"] == "lunch"


async def test_clear_hospital_and_doctor(queues):
    await queues.add(1, 7, 1, 100)
    await queues.add(1, 8, 1, 101)
    await queues.clear_doctor(1, 7)
    assert await queues.full(1, 7, 1) == []
    assert await queues.add(1, 7, 1, 100)  # запис про користувача теж очищений
    await queues.clear_hospital(1)
    assert await queues.full(1, 8, 1) == []
