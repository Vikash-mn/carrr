"""Add encrypted and masked driving licence fields to bookings.

Revision ID: a4f8b2c1d9e0
Revises: 9c2e7f4a1d8b
"""
from alembic import op
import sqlalchemy as sa


revision = "a4f8b2c1d9e0"
down_revision = "9c2e7f4a1d8b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Keep nullable so existing bookings remain untouched without fabricated driving licences.
    op.add_column("bookings", sa.Column("driving_licence_encrypted", sa.Text(), nullable=True))
    op.add_column("bookings", sa.Column("driving_licence_masked", sa.String(length=32), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("bookings") as batch:
        batch.drop_column("driving_licence_masked")
        batch.drop_column("driving_licence_encrypted")
