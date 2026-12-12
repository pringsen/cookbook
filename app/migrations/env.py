"""Alembic environment. The app runs migrations itself at start-up (db.init_db -> upgrade to head); the
alembic.ini at the repository root is only for making new revisions:

    DATA_DIR=$(mktemp -d) alembic revision -m "what changes"     # then write upgrade() by hand
"""
from alembic import context

from app.db import Base, engine

target_metadata = Base.metadata


def run() -> None:
    conn = context.config.attributes.get("connection")
    if conn is not None:  # called from init_db with an open connection
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    with engine.connect() as conn:
        context.configure(connection=conn, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise SystemExit("Offline (SQL script) migrations are not supported; the app migrates itself at start-up.")
run()
