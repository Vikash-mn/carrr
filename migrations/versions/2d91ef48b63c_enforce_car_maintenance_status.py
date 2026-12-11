"""Require an explicit maintenance status for every vehicle.

Revision ID: 2d91ef48b63c
Revises: 7b6e2f10c9a4
"""
from alembic import op
import sqlalchemy as sa


revision = "2d91ef48b63c"
down_revision = "7b6e2f10c9a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    op.execute(sa.text("UPDATE cars SET maintenance_status = 'operational' WHERE maintenance_status IS NULL"))
    columns = {column["name"]: column for column in sa.inspect(connection).get_columns("cars")}
    if columns["maintenance_status"]["nullable"]:
        with op.batch_alter_table("cars") as batch:
            batch.alter_column("maintenance_status", existing_type=sa.String(length=20), nullable=False)


def downgrade() -> None:
    with op.batch_alter_table("cars") as batch:
        batch.alter_column("maintenance_status", existing_type=sa.String(length=20), nullable=True)
