from datetime import datetime
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .crypto import EncryptedJSON, EncryptedString

JsonType = JSON().with_variant(JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class Hospital(Base):
    __tablename__ = "hospitals"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String, unique=True)
    address: Mapped[str] = mapped_column(String)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", JsonType, default=dict)

    accounts: Mapped[list["Account"]] = relationship(back_populates="hospital")


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String, unique=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, index=True)
    hospital_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("hospitals.id", ondelete="SET NULL"), index=True
    )
    position: Mapped[Optional[str]] = mapped_column(String)
    hired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    fired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    totp_secret: Mapped[Optional[str]] = mapped_column(EncryptedString)
    mfa_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")

    hospital: Mapped[Optional[Hospital]] = relationship(back_populates="accounts")


class Patient(Base):
    __tablename__ = "patients"

    id: Mapped[int] = mapped_column(primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"), unique=True)
    medical_history: Mapped[list[dict[str, Any]]] = mapped_column(EncryptedJSON, default=list)


class AuditLog(Base):
    """Append-only: ролі застосунку дозволено лише INSERT і SELECT (див. міграцію 0002)."""

    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)
    actor_id: Mapped[Optional[int]] = mapped_column(index=True)
    action: Mapped[str] = mapped_column(String, index=True)
    target_type: Mapped[Optional[str]] = mapped_column(String)
    target_id: Mapped[Optional[int]] = mapped_column()
    hospital_id: Mapped[Optional[int]] = mapped_column()
    ip: Mapped[Optional[str]] = mapped_column(String)
    details: Mapped[dict[str, Any]] = mapped_column(JsonType, default=dict)


class QueueEvent(Base):
    """Outbox подій черги: за ним Redis можна перебудувати та звірити (hospital.cli)."""

    __tablename__ = "queue_events"
    __table_args__ = (Index("ix_queue_events_hospital", "hospital_id", "id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    type: Mapped[str] = mapped_column(String)  # add | remove | complete | clear_doctor | clear_hospital | forget_user
    hospital_id: Mapped[int] = mapped_column()
    doctor_id: Mapped[Optional[int]] = mapped_column()
    room_number: Mapped[Optional[int]] = mapped_column()
    user_id: Mapped[Optional[int]] = mapped_column()
    queue_id: Mapped[Optional[int]] = mapped_column()
