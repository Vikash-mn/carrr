"""Add availability blocks, expiring holds, price snapshots and WhatsApp outbox.

Revision ID: 7b6e2f10c9a4
Revises: 5c37a19d6f42
"""
import re
import secrets
from datetime import datetime, timezone
from decimal import Decimal

from alembic import op
import sqlalchemy as sa


revision = "7b6e2f10c9a4"
down_revision = "5c37a19d6f42"
branch_labels = None
depends_on = None


def _as_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _new_reference(used):
    while True:
        reference = f"CR-{secrets.token_urlsafe(21)}"
        if reference not in used:
            used.add(reference)
            return reference


def _has_table(connection, table):
    return sa.inspect(connection).has_table(table)


def _columns(connection, table):
    return {column["name"]: column for column in sa.inspect(connection).get_columns(table)}


def _ensure_index(connection, name, table, columns, *, unique=False):
    indexes = {item["name"] for item in sa.inspect(connection).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=unique)


def upgrade() -> None:
    connection = op.get_bind()
    car_columns = _columns(connection, "cars")
    if "maintenance_status" not in car_columns:
        op.add_column("cars", sa.Column("maintenance_status", sa.String(length=20), nullable=True))
        op.execute(sa.text("UPDATE cars SET maintenance_status = 'operational' WHERE maintenance_status IS NULL"))
        with op.batch_alter_table("cars") as batch:
            batch.alter_column("maintenance_status", existing_type=sa.String(length=20), nullable=False)

    booking_columns = _columns(connection, "bookings")
    new_columns = {
        "hold_expires_at": sa.Column("hold_expires_at", sa.DateTime(timezone=True), nullable=True),
        "hourly_rate_snapshot": sa.Column("hourly_rate_snapshot", sa.Numeric(10, 2), nullable=True),
        "daily_rate_snapshot": sa.Column("daily_rate_snapshot", sa.Numeric(10, 2), nullable=True),
        "rental_duration_minutes": sa.Column("rental_duration_minutes", sa.Integer(), nullable=True),
        "extra_charges_snapshot": sa.Column("extra_charges_snapshot", sa.Numeric(10, 2), nullable=True),
        "discount_snapshot": sa.Column("discount_snapshot", sa.Numeric(10, 2), nullable=True),
        "security_deposit_snapshot": sa.Column("security_deposit_snapshot", sa.Numeric(10, 2), nullable=True),
        "final_total_snapshot": sa.Column("final_total_snapshot", sa.Numeric(10, 2), nullable=True),
    }
    for name, column in new_columns.items():
        if name not in booking_columns:
            op.add_column("bookings", column)

    bookings = connection.execute(sa.text(
        "SELECT b.id, b.booking_reference, b.pickup_datetime, b.return_datetime, b.rental_amount_estimate, "
        "c.price_per_hour, c.price_per_day, c.security_deposit "
        "FROM bookings b JOIN cars c ON c.id = b.car_id"
    )).all()
    used = {row[0] for row in connection.execute(sa.text("SELECT booking_reference FROM bookings"))}
    for row in bookings:
        booking_id, reference, pickup, returns, amount, hourly, daily, deposit = row
        duration = max(0, int((_as_utc(returns) - _as_utc(pickup)).total_seconds() // 60))
        if re.fullmatch(r"CR-\d{6}-[A-Fa-f0-9]{6}", reference or ""):
            reference = _new_reference(used)
            connection.execute(sa.text("UPDATE bookings SET booking_reference = :reference WHERE id = :id"), {"reference": reference, "id": booking_id})
        amount = Decimal(str(amount))
        daily = Decimal(str(daily))
        hourly = Decimal(str(hourly)) if hourly is not None else None
        deposit = Decimal(str(deposit)) if deposit is not None else Decimal("0.00")
        connection.execute(sa.text(
            "UPDATE bookings SET hourly_rate_snapshot=:hourly, daily_rate_snapshot=:daily, "
            "rental_duration_minutes=:duration, extra_charges_snapshot=0, discount_snapshot=0, "
            "security_deposit_snapshot=:deposit, final_total_snapshot=:total WHERE id=:id"
        ), {"hourly": str(hourly) if hourly is not None else None, "daily": str(daily), "duration": duration,
            "deposit": str(deposit), "total": str(amount + deposit), "id": booking_id})
    nullable_snapshot_columns = [
        "daily_rate_snapshot", "rental_duration_minutes", "extra_charges_snapshot",
        "discount_snapshot", "security_deposit_snapshot", "final_total_snapshot",
    ]
    current_booking_columns = _columns(connection, "bookings")
    columns_to_require = [name for name in nullable_snapshot_columns if current_booking_columns[name]["nullable"]]
    if columns_to_require:
        with op.batch_alter_table("bookings") as batch:
            for name in columns_to_require:
                batch.alter_column(name, existing_type=new_columns[name].type, nullable=False)
    _ensure_index(connection, "ix_bookings_hold_expires_at", "bookings", ["hold_expires_at"])

    if not _has_table(connection, "availability_blocks"):
        op.create_table(
        "availability_blocks",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("car_id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("service_notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("ends_at > starts_at", name="ck_availability_block_date_order"),
        sa.ForeignKeyConstraint(["car_id"], ["cars.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        )
    _ensure_index(connection, "ix_availability_blocks_car_id", "availability_blocks", ["car_id"])
    _ensure_index(connection, "ix_availability_blocks_kind", "availability_blocks", ["kind"])
    _ensure_index(connection, "ix_availability_blocks_car_dates", "availability_blocks", ["car_id", "starts_at", "ends_at"])

    if not _has_table(connection, "notification_outbox"):
        op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("booking_id", sa.Integer(), nullable=False),
        sa.Column("event_key", sa.String(length=160), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("recipient_phone", sa.String(length=30), nullable=False),
        sa.Column("template_name", sa.String(length=100), nullable=False),
        sa.Column("template_language", sa.String(length=20), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("provider_message_id", sa.String(length=120), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["booking_id"], ["bookings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        )
    _ensure_index(connection, "ix_notification_outbox_booking_id", "notification_outbox", ["booking_id"])
    _ensure_index(connection, "ix_notification_outbox_event_key", "notification_outbox", ["event_key"], unique=True)
    _ensure_index(connection, "ix_notification_outbox_event_type", "notification_outbox", ["event_type"])
    _ensure_index(connection, "ix_notification_outbox_status", "notification_outbox", ["status"])
    _ensure_index(connection, "ix_notification_outbox_provider_message_id", "notification_outbox", ["provider_message_id"])


def downgrade() -> None:
    op.drop_index("ix_notification_outbox_provider_message_id", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_status", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_event_type", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_event_key", table_name="notification_outbox")
    op.drop_index("ix_notification_outbox_booking_id", table_name="notification_outbox")
    op.drop_table("notification_outbox")
    op.drop_index("ix_availability_blocks_car_dates", table_name="availability_blocks")
    op.drop_index("ix_availability_blocks_kind", table_name="availability_blocks")
    op.drop_index("ix_availability_blocks_car_id", table_name="availability_blocks")
    op.drop_table("availability_blocks")
    op.drop_index("ix_bookings_hold_expires_at", table_name="bookings")
    with op.batch_alter_table("bookings") as batch:
        batch.drop_column("final_total_snapshot")
        batch.drop_column("security_deposit_snapshot")
        batch.drop_column("discount_snapshot")
        batch.drop_column("extra_charges_snapshot")
        batch.drop_column("rental_duration_minutes")
        batch.drop_column("daily_rate_snapshot")
        batch.drop_column("hourly_rate_snapshot")
        batch.drop_column("hold_expires_at")
    with op.batch_alter_table("cars") as batch:
        batch.drop_column("maintenance_status")
