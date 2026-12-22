"""Живий наскрізний тест працюючого стеку (потрібні: docker compose up, створений суперадмін root).

  ADMIN_PASSWORD='Orbit-Plum-Tractor-731' docker compose exec -T app python -m hospital.cli create-admin --username root --email root@example.com
  pip install httpx websockets pyotp && python scripts/smoke_test.py

Запити до /token розтягуються в часі, щоб не впиратися в ліміт входу Traefik (10/хв).
"""
import asyncio, json, os, ssl, sys, time, httpx, pyotp, websockets

# Параметри середовища: Compose (за замовчуванням) або Kubernetes, напр.
#   SMOKE_BASE_URL=http://hospital.localtest.me:8080 python scripts/smoke_test.py
PW = os.environ.get("ADMIN_PASSWORD", "Orbit-Plum-Tractor-731")
B = os.environ.get("SMOKE_BASE_URL", "https://localhost").rstrip("/")
TLS = B.startswith("https://")
WS_BASE = ("wss://" if TLS else "ws://") + B.split("://", 1)[1]
fails = 0


def check(name, ok, extra=""):
    global fails
    fails += 0 if ok else 1
    print(("PASS " if ok else "FAIL ") + name, str(extra)[:150] if not ok else "")


async def fresh_code(secret, used=set()):
    """Код TOTP, який ще не використовували (повторне використання коду заборонене)."""
    while True:
        for off in (0, 30):
            code = pyotp.TOTP(secret).at(time.time() + off)
            if code not in used:
                used.add(code)
                if off:
                    await asyncio.sleep(0)  # наступне вікно приймається завдяки valid_window=1
                return code
        await asyncio.sleep(2)


async def throttle(request):
    if request.url.path in ('/token', '/token/refresh', '/register'):
        await asyncio.sleep(6.5)


async def main():
    async with httpx.AsyncClient(base_url=B, verify=False, timeout=30, follow_redirects=False, event_hooks={"request": [throttle]}) as c:
        r = await c.get("/healthz")
        check("healthz", r.status_code == 200)
        if TLS:  # заголовки та редирект забезпечує Traefik (Compose); у kind-оверлеї ingress працює по HTTP
            r2 = await httpx.AsyncClient(timeout=10).get("http://localhost/healthz")
            check("HTTP redirects to HTTPS", r2.status_code in (301, 302, 307, 308) and r2.headers["location"].startswith("https://"), r2.status_code)
            check("HSTS header from Traefik", "max-age=31536000" in r.headers.get("strict-transport-security", ""), r.headers)
            check("nosniff header", r.headers.get("x-content-type-options") == "nosniff")
        else:
            print("SKIP HTTPS redirect / HSTS / nosniff (HTTP-режим)")
        check("/docs disabled", (await c.get("/docs")).status_code == 404)
        check("/metrics hidden", (await c.get("/metrics")).status_code == 404)
        check("/admin/register gone", (await c.post("/admin/register", data={})).status_code in (404, 405))

        # --- суперадмін: обов'язковий MFA ---
        r = await c.post("/token", data={"username": "root", "password": PW})
        check("admin login", r.status_code == 200, r.text)
        tk = r.json()
        adm = {"Authorization": "Bearer " + tk["access_token"]}
        check("admin blocked until MFA enrolled", (await c.get("/admin/hospitals/list", headers=adm)).status_code == 403)
        secret = (await c.post("/mfa/setup", headers=adm)).json()["secret"]
        r = await c.post("/mfa/enable", json={"otp": await fresh_code(secret)}, headers=adm)
        check("MFA enabled", r.status_code == 200, r.text)
        check("admin allowed after MFA", (await c.get("/admin/hospitals/list", headers=adm)).status_code == 200)
        check("login without OTP rejected", (await c.post("/token", data={"username": "root", "password": PW})).status_code == 401)
        r = await c.post("/token", data={"username": "root", "password": PW, "otp": await fresh_code(secret)})
        check("login with OTP", r.status_code == 200, r.text)
        tk = r.json()
        adm = {"Authorization": "Bearer " + tk["access_token"]}

        # --- refresh з ротацією ---
        r = await c.post("/token/refresh", json={"refresh_token": tk["refresh_token"]})
        check("refresh rotates", r.status_code == 200 and r.json()["refresh_token"] != tk["refresh_token"], r.text)
        new = r.json()
        r = await c.post("/token/refresh", json={"refresh_token": tk["refresh_token"]})
        check("refresh reuse detected -> 401", r.status_code == 401)
        check("all sessions revoked after reuse", (await c.get("/admin/hospitals/list", headers={"Authorization": "Bearer " + new["access_token"]})).status_code == 401)
        r = await c.post("/token", data={"username": "root", "password": PW, "otp": await fresh_code(secret)})
        adm = {"Authorization": "Bearer " + r.json()["access_token"]}

        # --- лікарня, лікар (MFA), пацієнт ---
        h = (await c.post("/admin/hospitals/add", json={"name": "City", "address": "Main 1"}, headers=adm)).json()["hospital_id"]
        r = await c.post("/admin/staff/add", json={"hospital_id": h, "username": "doc", "email": "doc@example.com", "password": PW, "position": "t"}, headers=adm)
        d = r.json()["staff_id"]
        check("weak staff password rejected", (await c.post("/admin/staff/add", json={"hospital_id": h, "username": "doc9", "email": "d9@example.com", "password": "password1234", "position": "t"}, headers=adm)).status_code == 422)
        await c.post("/register", data={"username": "pat", "email": "pat@example.com", "password": PW})
        doc_tok = (await c.post("/token", data={"username": "doc", "password": PW})).json()["access_token"]
        doc = {"Authorization": "Bearer " + doc_tok}
        check("staff needs MFA too", (await c.get("/staff/me", headers=doc)).status_code == 403)
        s2 = (await c.post("/mfa/setup", headers=doc)).json()["secret"]
        await c.post("/mfa/enable", json={"otp": await fresh_code(s2)}, headers=doc)
        pat = {"Authorization": "Bearer " + (await c.post("/token", data={"username": "pat", "password": PW})).json()["access_token"]}
        body = {"hospital_id": h, "doctor_id": d, "room_number": 1}

        # --- WebSocket з автентифікацією ---
        ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
        events = []

        async def ws_listen(token, ready):
            async with websockets.connect(f"{WS_BASE}/ws/queue/{h}/{d}", ssl=ctx if TLS else None) as ws:
                await ws.send(json.dumps({"token": token}))
                events.append(json.loads(await ws.recv()))
                ready.set()
                while True:
                    events.append(json.loads(await ws.recv()))

        ready = asyncio.Event()
        task = asyncio.create_task(ws_listen(doc_tok, ready))
        await asyncio.wait_for(ready.wait(), 10)
        try:
            async with websockets.connect(f"{WS_BASE}/ws/queue/{h}/{d}", ssl=ctx if TLS else None) as bad:
                await bad.send(json.dumps({"token": "garbage"}))
                await asyncio.wait_for(bad.recv(), 5)
            check("ws rejects bad token", False)
        except websockets.ConnectionClosed as e:
            check("ws rejects bad token", e.rcvd and e.rcvd.code == 4403, e)

        # --- черга, ідемпотентність, історія ---
        hdr = {**pat, "Idempotency-Key": "smoke-key-0001"}
        a = await c.post("/user/queue/add", json=body, headers=hdr)
        b = await c.post("/user/queue/add", json=body, headers=hdr)
        check("queue add + idempotent replay", a.status_code == 200 and a.json() == b.json(), a.text)
        r = await c.post("/staff/queue/remove_first", json={**body, "visit_notes": "n", "diagnosis": "SMOKEDIAG"}, headers=doc)
        check("complete visit", r.status_code == 200, r.text)
        await asyncio.sleep(1.5); task.cancel()
        check("ws events delivered across replicas", [e.get("type") for e in events] == ["subscribed", "queue_update", "queue_updated"], events)
        check("doctor reads history of own patient", (await c.get("/staff/patients/1/history", headers=doc)).json().get("history", [{}])[0].get("diagnosis") == "SMOKEDIAG")
        aud = (await c.get("/admin/audit", params={"action": "history_read"}, headers=adm)).json()
        check("audit trail visible to admin", len(aud) == 1, aud)

        # --- блокування входу ---
        codes = [(await c.post("/token", data={"username": "pat", "password": "wrong-password-1"})).status_code for _ in range(8)]
        check("lockout/rate limit engaged (429 appears)", 429 in codes, codes)
        check("locked even with right password", (await c.post("/token", data={"username": "pat", "password": PW})).status_code == 429)
    print("FAILED:", fails)
    return fails


sys.exit(1 if asyncio.run(main()) else 0)
