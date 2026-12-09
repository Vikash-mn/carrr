"""Default tracking challenges to email while retaining legacy channel rows.

Revision ID: f65a010c3b7d
Revises: d931a62e7f40
"""
from alembic import op
import sqlalchemy as sa


revision = "f65a010c3b7d"
down_revision = "d931a62e7f40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing SMS challenges remain stored for history. The application no
    # longer creates or accepts them; only the new-row database default changes.
    with op.batch_alter_table("booking_tracking_challenges") as batch:
        batch.alter_column(
            "delivery_channel",
            existing_type=sa.String(length=8),
            existing_nullable=False,
            existing_server_default=sa.text("'sms'"),
            server_default=sa.text("'email'"),
        )


def downgrade() -> None:
    with op.batch_alter_table("booking_tracking_challenges") as batch:
        batch.alter_column(
            "delivery_channel",
            existing_type=sa.String(length=8),
            existing_nullable=False,
            existing_server_default=sa.text("'email'"),
            server_default=sa.text("'sms'"),
        )
