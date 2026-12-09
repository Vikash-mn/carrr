"""Record the selected OTP delivery channel and constrain challenge state.

Revision ID: d931a62e7f40
Revises: c81df047e2b1
"""
from alembic import op
import sqlalchemy as sa


revision = "d931a62e7f40"
down_revision = "c81df047e2b1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "booking_tracking_challenges",
        sa.Column("delivery_channel", sa.String(length=8), server_default="sms", nullable=False),
    )
    with op.batch_alter_table("booking_tracking_challenges") as batch:
        batch.create_check_constraint(
            "ck_booking_tracking_channel",
            "delivery_channel IN ('sms', 'email')",
        )
        batch.create_check_constraint(
            "ck_booking_tracking_attempts_nonnegative",
            "attempts >= 0",
        )


def downgrade() -> None:
    with op.batch_alter_table("booking_tracking_challenges") as batch:
        batch.drop_constraint("ck_booking_tracking_attempts_nonnegative", type_="check")
        batch.drop_constraint("ck_booking_tracking_channel", type_="check")
        batch.drop_column("delivery_channel")
