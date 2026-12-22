import asyncio

import pyotp
import pytest
from sqlalchemy import select, text

from hospital.models import AuditLog, Patient
from tests.conftest import PASSWORD, create_superadmin, enroll_mfa
from tests.helpers import auth, login, make_world, register, tokens


# ----------------------------------------------------------------- паролі та блокування
async def test_weak_passwords_rejected(client):
    for weak in ("short1!", "passwordpassword", "qwertyuiop12", "aaaaaaaaaaaa"):
        r = await client.post("/register", data={"username": "weak", "email": "w@example.com", "password": weak})
        assert r.status_code == 422, weak


async def test_lockout_after_repeated_failures_even_with_right_password(client):
    await register(client, "alice")
    for _ in range(5):
        assert (await login(client, "alice", "wrong-password-1")).status_code == 401
    assert (await login(client, "alice")).status_code == 429
    assert (await login(client, "ghost-user")).status_code == 401  # інші логіни не зачеплені


async def test_lockout_is_identical_for_unknown_login(client):
    for _ in range(5):
        await login(client, "ghost", "whatever-12345")
    assert (await login(client, "ghost", "whatever-12345")).status_code == 429


# ----------------------------------------------------------------- refresh-токени
async def test_refresh_rotation_and_reuse_detection(client):
    await register(client, "alice")
    first = await tokens(client, "alice")
    r = await client.post("/token/refresh", json={"refresh_token": first["refresh_token"]})
    assert r.status_code == 200
    second = r.json()
    assert second["refresh_token"] != first["refresh_token"]
    assert (await client.get("/user/me", headers={"Authorization": f"Bearer {second['access_token']}"})).status_code == 200

    # повторне пред'явлення старого refresh = компрометація: відкликається все
    r = await client.post("/token/refresh", json={"refresh_token": first["refresh_token"]})
    assert r.status_code == 401
    assert (await client.get("/user/me", headers={"Authorization": f"Bearer {second['access_token']}"})).status_code == 401
    assert (await client.post("/token/refresh", json={"refresh_token": second["refresh_token"]})).status_code == 401


async def test_refresh_with_garbage_token(client):
    assert (await client.post("/token/refresh", json={"refresh_token": "nonsense"})).status_code == 401


# ----------------------------------------------------------------- MFA
@pytest.mark.parametrize("settings_overrides", [{"mfa_required_roles": ["admin", "staff"]}])
async def test_mfa_required_roles_must_enroll_then_need_otp(client):
    await create_superadmin(client)
    headers = await auth(client, "root")
    assert (await client.get("/admin/hospitals/list", headers=headers)).status_code == 403  # потрібна реєстрація MFA
    secret = await enroll_mfa(client, headers)
    assert (await client.get("/admin/hospitals/list", headers=headers)).status_code == 200

    assert (await login(client, "root")).status_code == 401  # без коду
    assert (await login(client, "root", otp="000000")).status_code == 401
    code = pyotp.TOTP(secret).now()
    r = await login(client, "root", otp=code)
    # той самий код повторно прийняти не можна (код уже використано під час enable)
    assert r.status_code == 401
    r = await login(client, "root", otp=pyotp.TOTP(secret).at(__import__("time").time() + 30))
    assert r.status_code == 200


async def test_mfa_secret_encrypted_at_rest(client):
    await register(client, "alice")
    headers = await auth(client, "alice")
    secret = (await client.post("/mfa/setup", headers=headers)).json()["secret"]
    async with client.app.state.engine.connect() as conn:
        raw = (await conn.execute(text("SELECT totp_secret FROM accounts WHERE username='alice'"))).scalar()
    assert raw and secret not in raw


# ----------------------------------------------------------------- шифрування історії
async def test_medical_history_encrypted_at_rest(client):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    await client.post(
        "/staff/queue/remove_first", json={**w["body"], "visit_notes": "n", "diagnosis": "SECRETDIAGNOSIS"},
        headers=w["doctor"],
    )
    async with client.app.state.engine.connect() as conn:
        raw = (await conn.execute(text("SELECT medical_history FROM patients"))).scalar()
    assert "SECRETDIAGNOSIS" not in raw
    async with client.app.state.sessionmaker() as session:
        patient = await session.scalar(select(Patient))
        assert patient.medical_history[0]["diagnosis"] == "SECRETDIAGNOSIS"


# ----------------------------------------------------------------- доступ до історії
async def test_history_limited_to_patients_of_own_hospital(client):
    w = await make_world(client)
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    await client.post("/staff/queue/remove_first", json={**w["body"], "visit_notes": "n"}, headers=w["doctor"])
    assert (await client.get("/staff/patients/1/history", headers=w["doctor"])).status_code == 200

    # лікар іншої лікарні
    r = await client.post("/admin/hospitals/add", json={"name": "Other", "address": "X"}, headers=w["admin"])
    other = r.json()["hospital_id"]
    await client.post(
        "/admin/staff/add",
        json={"hospital_id": other, "username": "doc2", "email": "doc2@example.com", "password": PASSWORD, "position": "p"},
        headers=w["admin"],
    )
    doc2 = await auth(client, "doc2")
    assert (await client.get("/staff/patients/1/history", headers=doc2)).status_code == 404
    assert (await client.get("/staff/patients/999/history", headers=doc2)).status_code == 404  # однакова відповідь


# ----------------------------------------------------------------- ізоляція за лікарнею
async def test_hospital_scoped_admin_cannot_touch_other_hospitals(client):
    w = await make_world(client)
    r = await client.post("/admin/hospitals/add", json={"name": "Other", "address": "X"}, headers=w["admin"])
    other = r.json()["hospital_id"]
    r = await client.post(
        "/admin/admins/add",
        json={"username": "scoped", "email": "scoped@example.com", "password": PASSWORD, "hospital_id": other},
        headers=w["admin"],
    )
    assert r.status_code == 201, r.text
    scoped = await auth(client, "scoped")

    hospitals = (await client.get("/admin/hospitals/list", headers=scoped)).json()
    assert [h["id"] for h in hospitals] == [other]
    assert (await client.get(f"/admin/hospitals/{w['hospital_id']}/staff", headers=scoped)).status_code == 403
    assert (await client.get(f"/admin/staff/{w['doctor_id']}", headers=scoped)).status_code == 404
    assert (await client.get("/admin/rooms/status", params={"hospital_id": w["hospital_id"]}, headers=scoped)).status_code == 403
    assert (await client.post("/admin/hospitals/add", json={"name": "N", "address": "A"}, headers=scoped)).status_code == 403
    assert (await client.get("/admin/staff/list", headers=scoped)).json() == []
    # лише суперадмін створює адмінів
    r = await client.post(
        "/admin/admins/add", json={"username": "x1x1x1", "email": "x@example.com", "password": PASSWORD}, headers=scoped
    )
    assert r.status_code == 403


# ----------------------------------------------------------------- аудит
async def test_audit_trail_records_sensitive_actions(client):
    w = await make_world(client)
    await login(client, "patient", "bad-password-1")
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    await client.post("/staff/queue/remove_first", json={**w["body"], "visit_notes": "n"}, headers=w["doctor"])
    await client.get("/staff/patients/1/history", headers=w["doctor"])
    async with client.app.state.sessionmaker() as session:
        actions = {a for (a,) in (await session.execute(select(AuditLog.action))).all()}
    assert {"login_ok", "login_failed", "hospital_added", "staff_added", "history_read"} <= actions
    rows = (await client.get("/admin/audit", params={"action": "history_read"}, headers=w["admin"])).json()
    assert rows and rows[0]["target_type"] == "patient"


# ----------------------------------------------------------------- ідемпотентність
async def test_idempotency_key_replays_response(client):
    w = await make_world(client)
    headers = {**w["patient"], "Idempotency-Key": "abc12345-key"}
    first = await client.post("/user/queue/add", json=w["body"], headers=headers)
    second = await client.post("/user/queue/add", json=w["body"], headers=headers)
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    # без ключа повтор відхиляється, бо пацієнт уже в черзі
    assert (await client.post("/user/queue/add", json=w["body"], headers=w["patient"])).status_code == 400


# ----------------------------------------------------------------- GDPR
async def test_export_and_account_deletion(client):
    w = await make_world(client)
    r = await client.get("/user/export", headers=w["patient"])
    assert r.status_code == 200 and r.json()["account"]["username"] == "patient"
    r = await client.post("/user/delete-account", json={"password": PASSWORD}, headers=w["patient"])
    assert r.status_code == 200
    assert (await client.get("/user/me", headers=w["patient"])).status_code == 401


async def test_admin_delete_requires_password_confirmation(client):
    w = await make_world(client)
    r = await client.post("/admin/delete", json={"email": "doc@example.com", "password": "wrong"}, headers=w["admin"])
    assert r.status_code == 403
    r = await client.post("/admin/delete", json={"email": "doc@example.com", "password": PASSWORD}, headers=w["admin"])
    assert r.status_code == 200


# ----------------------------------------------------------------- WebSocket
async def _ws_auth(client, hospital_id, doctor_id, token):
    """Мінімальний ASGI-клієнт WebSocket: повертає (код закриття | None, перше повідомлення)."""
    app = client.app
    sent, inbox = [], asyncio.Queue()
    await inbox.put({"type": "websocket.connect"})
    await inbox.put({"type": "websocket.receive", "text": '{"token": "%s"}' % token})

    async def receive():
        return await inbox.get()

    async def send(message):
        sent.append(message)
        if message["type"] in ("websocket.close",) or (message["type"] == "websocket.send"):
            await inbox.put({"type": "websocket.disconnect", "code": 1000})

    scope = {
        "type": "websocket", "path": f"/ws/queue/{hospital_id}/{doctor_id}", "raw_path": b"", "query_string": b"",
        "headers": [], "client": ("t", 1), "server": ("t", 80), "scheme": "ws", "subprotocols": [], "app": app,
        "root_path": "", "asgi": {"version": "3.0"},
    }
    await asyncio.wait_for(app(scope, receive, send), 5)
    close = next((m["code"] for m in sent if m["type"] == "websocket.close"), None)
    return close, [m for m in sent if m["type"] == "websocket.send"]


async def test_websocket_requires_valid_token_and_membership(client):
    w = await make_world(client)
    h, d = w["hospital_id"], w["doctor_id"]
    doctor_token = w["doctor"]["Authorization"].split()[1]
    patient_token = w["patient"]["Authorization"].split()[1]

    assert (await _ws_auth(client, h, d, "garbage"))[0] == 4403
    assert (await _ws_auth(client, h, d, doctor_token))[0] is None  # лікар слухає власну чергу
    assert (await _ws_auth(client, h, d + 1, doctor_token))[0] == 4403  # чужа черга
    assert (await _ws_auth(client, h, d, patient_token))[0] == 4403  # пацієнт поза чергою
    await client.post("/user/queue/add", json=w["body"], headers=w["patient"])
    assert (await _ws_auth(client, h, d, patient_token))[0] is None  # пацієнт у цій черзі
