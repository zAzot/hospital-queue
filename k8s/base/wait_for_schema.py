"""initContainer: чекає, поки міграції Alembic будуть застосовані до останньої ревізії.

Голову (head) беремо зі скриптів міграцій в образі, поточну ревізію читаємо з таблиці alembic_version
під роллю застосунку (потрібні лише SELECT-права). Так pod застосунку не отримує трафік раніше за схему БД.
"""
import asyncio
import os
import sys
import time

import asyncpg
from alembic.config import Config
from alembic.script import ScriptDirectory

HEAD = ScriptDirectory.from_config(Config("alembic.ini")).get_current_head()
DEADLINE = time.monotonic() + int(os.environ.get("WAIT_TIMEOUT_SECONDS", "300"))


async def current() -> str | None:
    password = open("/run/secrets/db_password", encoding="utf-8").read().strip()
    conn = await asyncpg.connect(
        host=os.environ["DB_HOST"], user=os.environ["DB_USER"], database=os.environ["DB_NAME"],
        password=password, timeout=5,
    )
    try:
        return await conn.fetchval("SELECT version_num FROM alembic_version")
    finally:
        await conn.close()


async def main() -> int:
    while time.monotonic() < DEADLINE:
        try:
            rev = await current()
            if rev == HEAD:
                print(f"schema is at head {HEAD}")
                return 0
            print(f"waiting for migrations: db={rev} head={HEAD}", flush=True)
        except Exception as exc:  # БД ще піднімається або таблиці ще немає
            print(f"waiting for database: {type(exc).__name__}", flush=True)
        await asyncio.sleep(3)
    print("timeout waiting for migrations", file=sys.stderr)
    return 1


sys.exit(asyncio.run(main()))
