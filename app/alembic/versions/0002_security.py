"""MFA, audit log, queue outbox, encrypted medical history

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

APP_ROLE = "app"


def upgrade() -> None:
    op.add_column("accounts", sa.Column("totp_secret", sa.Text))
    op.add_column("accounts", sa.Column("mfa_enabled", sa.Boolean, nullable=False, server_default="false"))

    # JSONB -> TEXT: нові записи шифруються застосунком; наявні лишаються читабельними (EncryptedJSON має fallback).
    op.execute("ALTER TABLE patients ALTER COLUMN medical_history DROP DEFAULT")
    op.execute("ALTER TABLE patients ALTER COLUMN medical_history TYPE TEXT USING medical_history::text")
    op.execute("ALTER TABLE patients ALTER COLUMN medical_history DROP NOT NULL")

    op.create_table(
        "audit_log",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_id", sa.Integer),
        sa.Column("action", sa.String, nullable=False),
        sa.Column("target_type", sa.String),
        sa.Column("target_id", sa.Integer),
        sa.Column("hospital_id", sa.Integer),
        sa.Column("ip", sa.String),
        sa.Column("details", JSONB, nullable=False, server_default="{}"),
    )
    op.create_index("ix_audit_log_ts", "audit_log", ["ts"])
    op.create_index("ix_audit_log_actor_id", "audit_log", ["actor_id"])
    op.create_index("ix_audit_log_action", "audit_log", ["action"])

    op.create_table(
        "queue_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("type", sa.String, nullable=False),
        sa.Column("hospital_id", sa.Integer, nullable=False),
        sa.Column("doctor_id", sa.Integer),
        sa.Column("room_number", sa.Integer),
        sa.Column("user_id", sa.Integer),
        sa.Column("queue_id", sa.Integer),
    )
    op.create_index("ix_queue_events_hospital", "queue_events", ["hospital_id", "id"])

    # Журнал аудиту незмінний для ролі застосунку: лише INSERT і SELECT.
    op.execute(
        f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM {APP_ROLE};
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.drop_table("queue_events")
    op.drop_table("audit_log")
    op.execute("ALTER TABLE patients ALTER COLUMN medical_history TYPE JSONB USING medical_history::jsonb")
    op.drop_column("accounts", "mfa_enabled")
    op.drop_column("accounts", "totp_secret")
