import pytest

from tests.conftest import PASSWORD
from tests.helpers import auth, login, make_world, register


@pytest.fixture
async def world(client):
    return await make_world(client)


async def test_register_login_and_me(client):
    await register(client, "alice")
    headers = await auth(client, "alice")
    r = await client.get("/user/me", headers=headers)
    assert r.status_code == 200 and r.json()["username"] == "alice" and r.json()["role"] == "user"


async def test_wrong_password_and_unknown_login_are_indistinguishable(client):
    await register(client, "alice")
    bad = await login(client, "alice", "wrong-password")
    unknown = await login(client, "nobody")
    assert bad.status_code == unknown.status_code == 401
    assert bad.json() == unknown.json()


async def test_duplicate_registration_rejected(client):
    await register(client, "alice")
    r = await client.post("/register", data={"username": "alice", "email": "o@example.com", "password": PASSWORD})
    assert r.status_code == 400


async def test_invalid_input_rejected(client):
    r = await client.post("/register", data={"username": "a b", "email": "not-an-email", "password": "123"})
    assert r.status_code == 422


async def test_admin_register_endpoint_is_gone(client):
    r = await client.post("/admin/register", data={"username": "root", "email": "r@example.com", "password": PASSWORD})
    assert r.status_code in (404, 405)


async def test_role_is_enforced_from_db_not_token(client, world):
    for path in ("/admin/hospitals/list", "/staff/me"):
        assert (await client.get(path, headers=world["patient"])).status_code == 403
    assert (await client.get("/admin/hospitals/list", headers=world["doctor"])).status_code == 403
    assert (await client.get("/user/me", headers=world["admin"])).status_code == 403
    assert (await client.get("/admin/hospitals/list")).status_code == 401


async def test_logout_revokes_token(client):
    await register(client, "alice")
    headers = await auth(client, "alice")
    assert (await client.post("/logout", headers=headers)).status_code == 200
    assert (await client.get("/user/me", headers=headers)).status_code == 401


async def test_password_change_revokes_old_tokens_and_returns_working_one(client):
    await register(client, "alice")
    old = await auth(client, "alice")
    new_password = "Violet-Harbor-Quartz-492"
    r = await client.post(
        "/user/update-password", json={"old_password": PASSWORD, "new_password": new_password}, headers=old
    )
    assert r.status_code == 200, r.text
    assert (await client.get("/user/me", headers=old)).status_code == 401
    fresh = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/user/me", headers=fresh)).status_code == 200
    assert (await login(client, "alice", new_password)).status_code == 200


async def test_firing_staff_takes_effect_immediately(client, world):
    r = await client.put(
        f"/admin/staff/{world['doctor_id']}", json={"fired_at": "2030-01-01T00:00:00Z"}, headers=world["admin"]
    )
    assert r.status_code == 200
    assert (await client.get("/staff/me", headers=world["doctor"])).status_code == 401
    assert (await login(client, "doc")).status_code == 403


async def test_queue_flow_end_to_end(client, world):
    body = world["body"]
    r = await client.post("/user/queue/add", json=body, headers=world["patient"])
    assert r.status_code == 200 and r.json()["queue_length"] == 1
    assert (await client.post("/user/queue/add", json=body, headers=world["patient"])).status_code == 400

    r = await client.get("/user/queue/position", params=body, headers=world["patient"])
    assert r.json()["position"] == 1

    r = await client.get("/staff/queue/all", params={"room_number": 1}, headers=world["doctor"])
    assert r.json()["total"] == 1 and r.json()["queue"][0]["username"] == "patient"

    r = await client.post(
        "/staff/queue/remove_first", json={**body, "visit_notes": "ok", "diagnosis": "flu"}, headers=world["doctor"]
    )
    assert r.status_code == 200, r.text
    assert (await client.get("/user/queue/position", params=body, headers=world["patient"])).status_code == 404

    r = await client.post("/staff/queue/remove_first", json={**body, "visit_notes": "x"}, headers=world["doctor"])
    assert r.status_code == 404

    r = await client.get("/staff/patients/1/history", headers=world["doctor"])
    assert r.status_code == 200 and r.json()["history"][0]["diagnosis"] == "flu"


async def test_staff_cannot_manage_foreign_queue(client, world):
    body = {**world["body"], "doctor_id": world["doctor_id"] + 99}
    r = await client.post("/staff/queue/remove_first", json={**body, "visit_notes": "x"}, headers=world["doctor"])
    assert r.status_code == 403
    r = await client.put("/staff/room/status", json={**body, "is_active": False}, headers=world["doctor"])
    assert r.status_code == 403


async def test_room_status_visible_to_admin(client, world):
    h, d = world["hospital_id"], world["doctor_id"]
    r = await client.put(
        "/staff/room/status",
        json={"hospital_id": h, "doctor_id": d, "room_number": 2, "is_active": False, "reason": "lunch"},
        headers=world["doctor"],
    )
    assert r.status_code == 200
    rooms = (await client.get("/admin/rooms/status", params={"hospital_id": h}, headers=world["admin"])).json()
    assert len(rooms) == 5
    assert next(x for x in rooms if x["room_number"] == 2)["is_active"] is False
    assert next(x for x in rooms if x["room_number"] == 1)["is_active"] is True


async def test_removing_hospital_detaches_staff_and_clears_queues(client, world):
    await client.post("/user/queue/add", json=world["body"], headers=world["patient"])
    r = await client.request(
        "DELETE", "/admin/hospitals/remove", json={"hospital_id": world["hospital_id"]}, headers=world["admin"]
    )
    assert r.status_code == 200
    r = await client.post("/user/queue/add", json=world["body"], headers=world["patient"])
    assert r.status_code == 200  # попередній запис очищено


async def test_health_metrics_and_headers(client):
    r = await client.get("/healthz")
    assert r.json() == {"status": "ok"}
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert (await client.get("/metrics")).status_code == 200
    assert (await client.get("/docs")).status_code == 404  # документація вимкнена за замовчуванням
