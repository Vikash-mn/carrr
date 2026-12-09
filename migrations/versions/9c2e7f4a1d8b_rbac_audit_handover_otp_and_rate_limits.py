"""Add admin roles, handover OTP tracking, audit logs, and DB rate limits.

Revision ID: 9c2e7f4a1d8b
Revises: f65a010c3b7d
"""
from alembic import op
import sqlalchemy as sa


revision = "9c2e7f4a1d8b"
down_revision = "f65a010c3b7d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing admin accounts safely default to 'admin'; promote trusted masters via CLI.
    op.add_column(
        "admins",
        sa.Column("role", sa.String(length=16), server_default="admin", nullable=False),
    )
    with op.batch_alter_table("admins") as batch:
        batch.create_check_constraint("ck_admins_role", "role IN ('master', 'admin')")

    op.add_column(
        "bookings",
        sa.Column("handover_completed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "bookings",
        sa.Column("handover_admin_id", sa.Integer(), nullable=True),
    )
    op.create_index("ix_bookings_handover_admin_id", "bookings", ["handover_admin_id"])
    with op.batch_alter_table("bookings") as batch:
        batch.create_foreign_key(
            "fk_bookings_handover_admin_id",
            "admins",
            ["handover_admin_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.create_table(
        "booking_handover_challenges",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("booking_id", sa.Integer(), nullable=False),
        sa.Column("otp_hash", sa.String(length=64), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("resend_count", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by_admin_id", sa.Integer(), nullable=True),
        sa.Column("consumed_by_admin_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("attempts >= 0", name="ck_booking_handover_attempts_nonnegative"),
        sa.CheckConstraint("resend_count >= 0", name="ck_booking_handover_resends_nonnegative"),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_admin_id"], ["admins.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["consumed_by_admin_id"], ["admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_booking_handover_challenges_booking_id", "booking_handover_challenges", ["booking_id"])
    op.create_index("ix_booking_handover_challenges_created_by_admin_id", "booking_handover_challenges", ["created_by_admin_id"])
    op.create_index("ix_booking_handover_challenges_consumed_by_admin_id", "booking_handover_challenges", ["consumed_by_admin_id"])
    op.create_index("ix_booking_handover_challenges_booking_created", "booking_handover_challenges", ["booking_id", "created_at"])
    op.create_index("ix_booking_handover_challenges_expiry", "booking_handover_challenges", ["expires_at"])

    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("admin_id", sa.Integer(), nullable=True),
        sa.Column("actor_username", sa.String(length=80), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=40), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("outcome", sa.String(length=20), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=False),
        sa.Column("metadata_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["admin_id"], ["admins.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_admin_audit_logs_admin_id", "admin_audit_logs", ["admin_id"])
    op.create_index("ix_admin_audit_logs_action", "admin_audit_logs", ["action"])
    op.create_index("ix_admin_audit_logs_outcome", "admin_audit_logs", ["outcome"])
    op.create_index("ix_admin_audit_logs_correlation_id", "admin_audit_logs", ["correlation_id"])
    op.create_index("ix_admin_audit_logs_created_at", "admin_audit_logs", ["created_at"])
    op.create_index("ix_admin_audit_logs_action_created", "admin_audit_logs", ["action", "created_at"])

    op.create_table(
        "security_rate_limits",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("bucket_key_hash", sa.String(length=64), nullable=False),
        sa.Column("window_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("hit_count", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("bucket_key_hash"),
    )
    op.create_index("ix_security_rate_limits_updated_at", "security_rate_limits", ["updated_at"])


def downgrade() -> None:
    op.drop_index("ix_security_rate_limits_updated_at", table_name="security_rate_limits")
    op.drop_table("security_rate_limits")

    op.drop_index("ix_admin_audit_logs_action_created", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_created_at", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_correlation_id", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_outcome", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_action", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_admin_id", table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")

    op.drop_index("ix_booking_handover_challenges_expiry", table_name="booking_handover_challenges")
    op.drop_index("ix_booking_handover_challenges_booking_created", table_name="booking_handover_challenges")
    op.drop_index("ix_booking_handover_challenges_consumed_by_admin_id", table_name="booking_handover_challenges")
    op.drop_index("ix_booking_handover_challenges_created_by_admin_id", table_name="booking_handover_challenges")
    op.drop_index("ix_booking_handover_challenges_booking_id", table_name="booking_handover_challenges")
    op.drop_table("booking_handover_challenges")

    with op.batch_alter_table("bookings") as batch:
        batch.drop_constraint("fk_bookings_handover_admin_id", type_="foreignkey")
    op.drop_index("ix_bookings_handover_admin_id", table_name="bookings")
    with op.batch_alter_table("bookings") as batch:
        batch.drop_column("handover_admin_id")
        batch.drop_column("handover_completed_at")

    with op.batch_alter_table("admins") as batch:
        batch.drop_constraint("ck_admins_role", type_="check")
        batch.drop_column("role")
