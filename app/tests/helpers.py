from tests.conftest import PASSWORD, create_superadmin


async def register(client, username, email=None, password=PASSWORD):
    r = await client.post(
        "/register", data={"username": username, "email": email or f"{username}@example.com", "password": password}
    )
    assert r.status_code == 201, r.text


async def login(client, username, password=PASSWORD, otp=None):
    data = {"username": username, "password": password}
    if otp:
        data["otp"] = otp
    return await client.post("/token", data=data)


async def tokens(client, username, password=PASSWORD, otp=None) -> dict:
    r = await login(client, username, password, otp)
    assert r.status_code == 200, r.text
    return r.json()


async def auth(client, username, **kw) -> dict:
    return {"Authorization": f"Bearer {(await tokens(client, username, **kw))['access_token']}"}


async def make_world(client, admin_username="root"):
    """Суперадмін, лікарня, лікар і пацієнт."""
    await create_superadmin(client, admin_username)
    admin = await auth(client, admin_username)
    r = await client.post("/admin/hospitals/add", json={"name": "City", "address": "Main 1"}, headers=admin)
    hospital_id = r.json()["hospital_id"]
    r = await client.post(
        "/admin/staff/add",
        json={
            "hospital_id": hospital_id,
            "username": "doc",
            "email": "doc@example.com",
            "password": PASSWORD,
            "position": "therapist",
        },
        headers=admin,
    )
    doctor_id = r.json()["staff_id"]
    await register(client, "patient")
    return {
        "admin": admin,
        "doctor": await auth(client, "doc"),
        "patient": await auth(client, "patient"),
        "hospital_id": hospital_id,
        "doctor_id": doctor_id,
        "body": {"hospital_id": hospital_id, "doctor_id": doctor_id, "room_number": 1},
    }
