"""Add UUID public car identifiers and expiring booking status access.

Revision ID: 5c37a19d6f42
Revises: a09e654a22c2
"""
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


revision = "5c37a19d6f42"
down_revision = "a09e654a22c2"
branch_labels = None
depends_on = None


def _as_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def upgrade() -> None:
    op.add_column("cars", sa.Column("public_id", sa.String(length=36), nullable=True))
    connection = op.get_bind()
    for (car_id,) in connection.execute(sa.text("SELECT id FROM cars")):
        connection.execute(
            sa.text("UPDATE cars SET public_id = :public_id WHERE id = :car_id"),
            {"public_id": str(uuid4()), "car_id": car_id},
        )
    with op.batch_alter_table("cars") as batch:
        batch.alter_column("public_id", existing_type=sa.String(length=36), nullable=False)
    op.create_index("ix_cars_public_id", "cars", ["public_id"], unique=True)

    op.add_column("bookings", sa.Column("public_access_expires_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("bookings", sa.Column("public_access_revoked_at", sa.DateTime(timezone=True), nullable=True))
    rows = connection.execute(sa.text("SELECT id, created_at, return_datetime FROM bookings"))
    for booking_id, created_at, return_datetime in rows:
        created_expiry = _as_utc(created_at) + timedelta(days=90)
        trip_expiry = _as_utc(return_datetime) + timedelta(days=30)
        expiry = max(created_expiry, trip_expiry)
        connection.execute(
            sa.text("UPDATE bookings SET public_access_expires_at = :expiry WHERE id = :booking_id"),
            {"expiry": expiry, "booking_id": booking_id},
        )
    with op.batch_alter_table("bookings") as batch:
        batch.alter_column("public_access_expires_at", existing_type=sa.DateTime(timezone=True), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("bookings") as batch:
        batch.drop_column("public_access_revoked_at")
        batch.drop_column("public_access_expires_at")
    op.drop_index("ix_cars_public_id", table_name="cars")
    with op.batch_alter_table("cars") as batch:
        batch.drop_column("public_id")
