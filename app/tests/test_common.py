import pytest
from fastapi import HTTPException

from hospital.idempotency import Idempotency
from tests.conftest import PASSWORD
from tests.helpers import auth, make_world, register


async def test_idempotency_run_executes_once_and_replays(redis):
    calls = []

    async def action():
        calls.append(1)
        return {"n": len(calls)}

    idem = Idempotency(redis, "t")
    idem._key = "idem:t:key-123456"
    assert await idem.run(action) == {"n": 1}
    assert await idem.run(action) == {"n": 1}
    assert len(calls) == 1


async def test_idempotency_run_releases_key_on_failure(redis):
    idem = Idempotency(redis, "t")
    idem._key = "idem:t:key-abcdef"

    async def boom():
        raise HTTPException(400, "nope")

    with pytest.raises(HTTPException):
        await idem.run(boom)

    async def fine():
        return {"ok": True}

    assert await idem.run(fine) == {"ok": True}  # ключ не «залип» після помилки


async def test_without_header_every_call_runs(redis):
    calls = []

    async def action():
        calls.append(1)
        return {}

    idem = Idempotency(redis, "t")  # без _key: ідемпотентність вимкнена
    await idem.run(action)
    await idem.run(action)
    assert len(calls) == 2


async def test_profile_routes_shared_by_all_roles(client):
    w = await make_world(client)
    for prefix, headers, role in (("/user", w["patient"], "user"), ("/staff", w["doctor"], "staff"), ("/admin", w["admin"], "admin")):
        assert (await client.get(f"{prefix}/home", headers=headers)).json() == {"message": "stub"}
        assert (await client.get(f"{prefix}/me", headers=headers)).json()["role"] == role


async def test_unique_checks_for_username_and_email(client):
    await register(client, "alice")
    await register(client, "bob")
    headers = await auth(client, "bob")
    r = await client.post("/user/update-username", json={"new_username": "alice"}, headers=headers)
    assert r.status_code == 400 and "already taken" in r.json()["detail"]
    r = await client.post("/user/update-email", json={"new_email": "alice@example.com", "password": PASSWORD}, headers=headers)
    assert r.status_code == 400
    # власні значення не вважаються дублікатом
    assert (await client.post("/user/update-username", json={"new_username": "bob"}, headers=headers)).status_code == 200


async def test_foreign_staff_is_reported_as_not_found(client):
    w = await make_world(client)
    r = await client.post("/admin/hospitals/add", json={"name": "Other", "address": "X"}, headers=w["admin"])
    other = r.json()["hospital_id"]
    await client.post(
        "/admin/admins/add",
        json={"username": "scoped", "email": "scoped@example.com", "password": PASSWORD, "hospital_id": other},
        headers=w["admin"],
    )
    scoped = await auth(client, "scoped")
    for method, path in (("GET", f"/admin/staff/{w['doctor_id']}"), ("PUT", f"/admin/staff/{w['doctor_id']}")):
        r = await client.request(method, path, json={"position": "x"} if method == "PUT" else None, headers=scoped)
        assert r.status_code == 404, (method, r.text)
    r = await client.request("DELETE", "/admin/staff/remove", json={"staff_id": w["doctor_id"]}, headers=scoped)
    assert r.status_code == 404
