"""Add verified booking tracking and multi-channel notification support.

Revision ID: c81df047e2b1
Revises: 2d91ef48b63c
"""
from alembic import op
import sqlalchemy as sa


revision = "c81df047e2b1"
down_revision = "2d91ef48b63c"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("payment_status", sa.String(length=24), nullable=True))
    op.add_column("bookings", sa.Column("customer_safe_remarks", sa.Text(), nullable=True))
    op.execute(sa.text("UPDATE bookings SET payment_status = 'not_recorded' WHERE payment_status IS NULL"))
    with op.batch_alter_table("bookings") as batch:
        batch.alter_column("payment_status", existing_type=sa.String(length=24), nullable=False)

    op.add_column("site_settings", sa.Column("sms_notifications_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))
    op.add_column("site_settings", sa.Column("email_notifications_enabled", sa.Boolean(), server_default=sa.false(), nullable=False))

    op.add_column("notification_outbox", sa.Column("channel", sa.String(length=16), server_default="whatsapp", nullable=True))
    op.add_column("notification_outbox", sa.Column("recipient_email", sa.String(length=254), nullable=True))
    op.add_column("notification_outbox", sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(sa.text("UPDATE notification_outbox SET channel = 'whatsapp' WHERE channel IS NULL"))
    with op.batch_alter_table("notification_outbox") as batch:
        batch.alter_column("channel", existing_type=sa.String(length=16), nullable=False, server_default="whatsapp")
        batch.alter_column("recipient_phone", existing_type=sa.String(length=30), nullable=True)
    op.create_index("ix_notification_outbox_channel", "notification_outbox", ["channel"])
    op.create_index("ix_notification_outbox_next_attempt_at", "notification_outbox", ["next_attempt_at"])

    op.create_table(
        "booking_status_history",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("booking_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(length=20), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("changed_by_admin_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["changed_by_admin_id"], ["admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_booking_status_history_booking_id", "booking_status_history", ["booking_id"])
    op.create_index("ix_booking_status_history_changed_by_admin_id", "booking_status_history", ["changed_by_admin_id"])
    op.create_index("ix_booking_status_history_booking_time", "booking_status_history", ["booking_id", "created_at"])

    op.create_table(
        "booking_tracking_challenges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("booking_id", sa.Integer(), nullable=True),
        sa.Column("challenge_token_hash", sa.String(length=64), nullable=False),
        sa.Column("otp_hash", sa.String(length=64), nullable=True),
        sa.Column("rate_key_hash", sa.String(length=64), nullable=False),
        sa.Column("ip_key_hash", sa.String(length=64), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("challenge_token_hash"),
    )
    op.create_index("ix_booking_tracking_challenges_booking_id", "booking_tracking_challenges", ["booking_id"])
    op.create_index("ix_booking_tracking_challenges_ip_created", "booking_tracking_challenges", ["ip_key_hash", "created_at"])
    op.create_index("ix_booking_tracking_challenges_rate_created", "booking_tracking_challenges", ["rate_key_hash", "created_at"])
    op.create_index("ix_booking_tracking_challenges_expiry", "booking_tracking_challenges", ["expires_at"])

    op.create_table(
        "booking_tracking_sessions",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("booking_id", sa.Integer(), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_booking_tracking_sessions_booking_id", "booking_tracking_sessions", ["booking_id"])
    op.create_index("ix_booking_tracking_sessions_expires_at", "booking_tracking_sessions", ["expires_at"])


def downgrade() -> None:
    op.drop_index("ix_booking_tracking_sessions_expires_at", table_name="booking_tracking_sessions")
    op.drop_index("ix_booking_tracking_sessions_booking_id", table_name="booking_tracking_sessions")
    op.drop_table("booking_tracking_sessions")

    op.drop_index("ix_booking_tracking_challenges_expiry", table_name="booking_tracking_challenges")
    op.drop_index("ix_booking_tracking_challenges_rate_created", table_name="booking_tracking_challenges")
    op.drop_index("ix_booking_tracking_challenges_ip_created", table_name="booking_tracking_challenges")
    op.drop_index("ix_booking_tracking_challenges_booking_id", table_name="booking_tracking_challenges")
    op.drop_table("booking_tracking_challenges")

    op.drop_index("ix_booking_status_history_booking_time", table_name="booking_status_history")
    op.drop_index("ix_booking_status_history_changed_by_admin_id", table_name="booking_status_history")
    op.drop_index("ix_booking_status_history_booking_id", table_name="booking_status_history")
    op.drop_table("booking_status_history")

    op.drop_index("ix_notification_outbox_next_attempt_at", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_channel", table_name="notification_outbox")
    op.execute(sa.text("UPDATE notification_outbox SET recipient_phone = '' WHERE recipient_phone IS NULL"))
    with op.batch_alter_table("notification_outbox") as batch:
        batch.alter_column("recipient_phone", existing_type=sa.String(length=30), nullable=False)
        batch.drop_column("next_attempt_at")
        batch.drop_column("recipient_email")
        batch.drop_column("channel")
    op.drop_column("site_settings", "email_notifications_enabled")
    op.drop_column("site_settings", "sms_notifications_enabled")

    with op.batch_alter_table("bookings") as batch:
        batch.drop_column("customer_safe_remarks")
        batch.drop_column("payment_status")
