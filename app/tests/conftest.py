from pathlib import Path

import fakeredis
import httpx
import pyotp
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import StaticPool

from hospital.common.accounts import create_account
from hospital.main import create_app
from hospital.models import Base
from hospital.schemas import AdminAddRequest
from hospital.settings import Settings

APP_DIR = Path(__file__).resolve().parent.parent
PASSWORD = "Orbit-Plum-Tractor-731"
FERNET_KEY = Fernet.generate_key().decode()


def make_settings(**overrides) -> Settings:
    values = dict(
        database_url="sqlite+aiosqlite://",
        redis_url="redis://unused",
        jwt_secret="x" * 40,
        data_encryption_keys=FERNET_KEY,
        mfa_required_roles=[],
        casbin_model=str(APP_DIR / "policy" / "model.conf"),
        casbin_policy=str(APP_DIR / "policy" / "policy.csv"),
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture
def settings_overrides() -> dict:
    return {}


@pytest.fixture
def settings(settings_overrides) -> Settings:
    return make_settings(**settings_overrides)


@pytest_asyncio.fixture
async def redis():
    client = fakeredis.FakeAsyncRedis(decode_responses=True)
    yield client
    await client.flushall()
    await client.aclose()


@pytest_asyncio.fixture
async def client(settings, redis):
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    app = create_app(settings, engine=engine, redis=redis)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            http.app = app
            yield http
    await engine.dispose()


async def create_superadmin(client, username="root", hospital_id=None) -> None:
    """Імітація `python -m hospital.cli create-admin`."""
    data = AdminAddRequest(username=username, email=f"{username}@example.com", password=PASSWORD)
    async with client.app.state.sessionmaker() as session:
        await create_account(session, data, "admin", hospital_id)
        await session.commit()


async def enroll_mfa(client, headers) -> str:
    secret = (await client.post("/mfa/setup", headers=headers)).json()["secret"]
    r = await client.post("/mfa/enable", json={"otp": pyotp.TOTP(secret).now()}, headers=headers)
    assert r.status_code == 200, r.text
    return secret
