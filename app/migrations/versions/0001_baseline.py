"""Baseline: the schema of v1.16, as built by create_all() plus db.LEGACY_COLUMNS.

Databases from before Alembic are brought to this point by db.legacy_bootstrap() and stamped with it.

Revision ID: 0001
Revises:
Create Date: 2026-12-12
"""
revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
