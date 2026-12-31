"""add plc_released and hold_reason to mo_batch

Revision ID: 20261231_0018
Revises: 20260414_0017
Create Date: 2026-12-31
"""

from alembic import op
import sqlalchemy as sa


revision = "20261231_0018"
down_revision = "20260414_0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Existing rows were already handed to the PLC, so they default to released.
    op.add_column(
        "mo_batch",
        sa.Column("plc_released", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.add_column("mo_batch", sa.Column("hold_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("mo_batch", "hold_reason")
    op.drop_column("mo_batch", "plc_released")
