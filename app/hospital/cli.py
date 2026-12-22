"""Адміністративні команди: python -m hospital.cli <команда>

  create-admin   створити суперадміністратора (пароль: ADMIN_PASSWORD або інтерактивно)
  rebuild-queues відновити черги в Redis з outbox (--force перезаписує наявні)
  reconcile      порівняти Redis з outbox; --fix перебудовує Redis, якщо є розбіжності
  compact-outbox замінити історію outbox знімком поточного стану (історія не росте безмежно)
  rotate-keys    перешифрувати чутливі поля новим першим ключем DATA_ENCRYPTION_KEYS
"""
import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from . import crypto, outbox
from .common.accounts import create_account
from .main import create_engine
from .models import Account, Patient
from .queues import QueueService
from .redis_client import build_redis
from .schemas import AdminAddRequest, set_password_policy
from .settings import get_settings


async def _create_admin(args) -> int:
    settings = get_settings()
    set_password_policy(settings.password_min_length, settings.password_min_score)
    password = os.environ.get("ADMIN_PASSWORD") or getpass.getpass("Password: ")
    data = AdminAddRequest(username=args.username, email=args.email, password=password)
    engine = create_engine(settings)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        account = await create_account(session, data, "admin", None)
        await session.commit()
    await engine.dispose()
    print(f"Superadmin created: id={account.id}. Enable MFA after the first login (/mfa/setup).")
    return 0


async def _with_services(fn):
    settings = get_settings()
    crypto.configure(settings.data_encryption_keys.get_secret_value())
    engine = create_engine(settings)
    redis = build_redis(settings)
    queues = QueueService(redis, settings.avg_visit_minutes)
    try:
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            return await fn(session, queues)
    finally:
        await redis.aclose()
        await engine.dispose()


async def _rebuild(args) -> int:
    async def run(session, queues):
        return await outbox.rebuild(session, queues, force=args.force)

    print(f"Restored {await _with_services(run)} queue entries")
    return 0


async def _reconcile(args) -> int:
    async def run(session, queues):
        problems = await outbox.reconcile(session, queues)
        for p in problems:
            print("MISMATCH", p)
        if problems and args.fix:
            print(f"Rebuilt {await outbox.rebuild(session, queues, force=True)} entries")
        return problems

    problems = await _with_services(run)
    print("OK: Redis matches outbox" if not problems else f"{len(problems)} mismatches")
    return 1 if problems and not args.fix else 0


async def _compact(args) -> int:
    async def run(session, queues):
        return await outbox.compact(session)

    removed, kept = await _with_services(run)
    print(f"Outbox compacted: removed {removed} events, kept {kept}")
    return 0


async def _rotate(args) -> int:
    async def run(session, queues):
        count = 0
        for account in (await session.scalars(select(Account).where(Account.totp_secret.is_not(None)))).all():
            flag_modified(account, "totp_secret")  # перезапис шифрує першим ключем
            count += 1
        for patient in (await session.scalars(select(Patient))).all():
            flag_modified(patient, "medical_history")
            count += 1
        await session.commit()
        return count

    print(f"Re-encrypted {await _with_services(run)} rows")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="hospital.cli", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create-admin")
    c.add_argument("--username", required=True)
    c.add_argument("--email", required=True)
    c.set_defaults(fn=_create_admin)
    r = sub.add_parser("rebuild-queues")
    r.add_argument("--force", action="store_true")
    r.set_defaults(fn=_rebuild)
    q = sub.add_parser("reconcile")
    q.add_argument("--fix", action="store_true")
    q.set_defaults(fn=_reconcile)
    z = sub.add_parser("compact-outbox")
    z.set_defaults(fn=_compact)
    k = sub.add_parser("rotate-keys")
    k.set_defaults(fn=_rotate)
    args = parser.parse_args(argv)
    return asyncio.run(args.fn(args))


if __name__ == "__main__":
    sys.exit(main())
