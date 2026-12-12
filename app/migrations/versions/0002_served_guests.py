"""Who was at the table: one row per person in served_guests instead of comma text.

Copies the names from cook_logs.guests and meal_plan.guests. The text columns stay (the app keeps them up to
date) so an older image still works after a rollback.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12
"""
import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def split(text):
    seen, out = set(), []
    for p in (text or "").split(","):
        p = " ".join(p.split())[:120]
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def upgrade() -> None:
    bind = op.get_bind()
    if not sa.inspect(bind).has_table("served_guests"):  # a new database already has it from create_all()
        op.create_table(
            "served_guests",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("cook_log_id", sa.Integer, sa.ForeignKey("cook_logs.id", ondelete="CASCADE"), nullable=True),
            sa.Column("meal_plan_id", sa.Integer, sa.ForeignKey("meal_plan.id", ondelete="CASCADE"), nullable=True),
            sa.Column("position", sa.Integer, nullable=False, server_default="0"),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("name_key", sa.String(120), nullable=False),
        )
        op.create_index("ix_served_guests_cook_log_id", "served_guests", ["cook_log_id"])
        op.create_index("ix_served_guests_meal_plan_id", "served_guests", ["meal_plan_id"])
        op.create_index("ix_served_guests_name_key", "served_guests", ["name_key"])
    served = sa.table("served_guests", sa.column("cook_log_id"), sa.column("meal_plan_id"), sa.column("position"),
                      sa.column("name"), sa.column("name_key"))
    for table, fk in (("cook_logs", "cook_log_id"), ("meal_plan", "meal_plan_id")):
        rows = bind.execute(sa.text(
            f"SELECT id, guests FROM {table} WHERE guests <> '' AND id NOT IN "
            f"(SELECT {fk} FROM served_guests WHERE {fk} IS NOT NULL)")).all()
        values = [{"cook_log_id": None, "meal_plan_id": None, fk: rid, "position": i, "name": n, "name_key": n.lower()}
                  for rid, text in rows for i, n in enumerate(split(text))]
        if values:
            op.bulk_insert(served, values)


def downgrade() -> None:
    op.drop_table("served_guests")
