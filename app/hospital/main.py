import asyncio
import ssl
import time
import uuid
from contextlib import asynccontextmanager

import casbin
import structlog
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from prometheus_fastapi_instrumentator import Instrumentator
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from . import crypto
from .audit import AuditService
from .common.access import may_watch_queue
from .logging import configure_logging, get_logger
from .maintenance import Maintenance
from .models import Account
from .queues import QueueService
from .realtime import RealtimeHub
from .redis_client import build_redis
from .routers import admin, mfa, public, staff, user
from .schemas import set_password_policy
from .security import LoginGuard, TokenService, Totp
from .settings import Settings, get_settings

log = get_logger()

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
}
WS_AUTH_TIMEOUT = 5


def create_engine(settings: Settings) -> AsyncEngine:
    # Перед PgBouncer у режимі transaction prepared statements вимикаються.
    connect_args: dict = {"statement_cache_size": 0, "prepared_statement_cache_size": 0}
    if settings.db_ssl_ca:  # TLS із перевіркою сертифіката та імені сервера
        connect_args["ssl"] = ssl.create_default_context(cafile=settings.db_ssl_ca)
    return create_async_engine(
        settings.resolved_database_url(), pool_size=5, max_overflow=5, pool_pre_ping=True, connect_args=connect_args
    )


def create_app(
    settings: Settings | None = None, engine: AsyncEngine | None = None, redis: Redis | None = None
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    crypto.configure(settings.data_encryption_keys.get_secret_value())
    set_password_policy(settings.password_min_length, settings.password_min_score)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.engine = engine or create_engine(settings)
        app.state.redis = redis or build_redis(settings)
        app.state.sessionmaker = async_sessionmaker(app.state.engine, expire_on_commit=False)
        app.state.tokens = TokenService(settings, app.state.redis)
        app.state.queues = QueueService(app.state.redis, settings.avg_visit_minutes)
        app.state.hub = RealtimeHub(app.state.redis)
        app.state.audit = AuditService(app.state.sessionmaker)
        app.state.guard = LoginGuard(app.state.redis, settings.lockout_attempts, settings.lockout_minutes)
        app.state.totp = Totp(app.state.redis, settings.mfa_issuer)
        app.state.enforcer = casbin.Enforcer(settings.casbin_model, settings.casbin_policy)
        app.state.maintenance = Maintenance(settings, app.state.redis, app.state.sessionmaker, app.state.queues)
        await app.state.hub.start()
        app.state.maintenance.start()
        log.info("app_started")
        yield
        await app.state.maintenance.stop()
        await app.state.hub.stop()
        if redis is None:
            await app.state.redis.aclose()
        if engine is None:
            await app.state.engine.dispose()

    docs = {} if settings.enable_docs else {"docs_url": None, "redoc_url": None, "openapi_url": None}
    app = FastAPI(title="Hospital queue", lifespan=lifespan, **docs)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(request_id=request_id)
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["x-request-id"] = request_id
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if request.url.path not in ("/healthz", "/readyz", "/metrics"):
            log.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                ms=round((time.perf_counter() - started) * 1000, 1),
            )
        return response

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        log.error("unhandled_error", path=request.url.path, exc_info=exc)
        return JSONResponse(status_code=500, content={"detail": "Internal server error"})

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    async def readyz(request: Request):
        try:
            async with request.app.state.engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            await request.app.state.redis.ping()
        except Exception as exc:
            log.warning("not_ready", error=str(exc))
            raise HTTPException(503, "Not ready")
        return {"status": "ready"}

    for module in (public, user, staff, admin, mfa):
        app.include_router(module.router)

    @app.websocket("/ws/queue/{hospital_id}/{doctor_id}")
    async def queue_socket(websocket: WebSocket, hospital_id: int, doctor_id: int):
        """Перше повідомлення: {"token": "<access>", "last_event_id": "<необов'язково>"}; токен не передається в URL."""
        await websocket.accept()
        state = websocket.app.state
        try:
            first = await asyncio.wait_for(websocket.receive_json(), WS_AUTH_TIMEOUT)
            payload = await state.tokens.verify(first.get("token", "")) if isinstance(first, dict) else None
            account = None
            if payload:
                async with state.sessionmaker() as session:
                    account = await session.get(Account, payload.sub)
            if account is None or not await may_watch_queue(account, hospital_id, doctor_id, state.queues):
                await websocket.close(code=4403)
                return
        except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
            await websocket.close(code=4401)
            return
        await websocket.send_json({"type": "subscribed"})
        key = await state.hub.register(websocket, hospital_id, doctor_id, first.get("last_event_id"))
        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            state.hub.disconnect(websocket, key)

    Instrumentator(excluded_handlers=["/healthz", "/readyz", "/metrics"]).instrument(app).expose(
        app, include_in_schema=False
    )
    return app
