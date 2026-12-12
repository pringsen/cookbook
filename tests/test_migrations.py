"""Alembic start-up migration from a v1.16 database: guests move from comma text to served_guests rows, the
text columns stay in step for older images, and guests can't be compared in SQL by mistake.
# needs: seeds/v116_guests.py
"""
import re

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from app.db import CookLog, MealPlan, ServedGuest, SessionLocal, engine
from app.main import app  # starting the app runs the migrations

with engine.connect() as conn:
    assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0002"
    rows = conn.execute(text("SELECT cook_log_id, meal_plan_id, position, name, name_key FROM served_guests "
                             "ORDER BY id")).all()
assert [(r.name, r.name_key) for r in rows] == [("Anna", "anna"), ("tom", "tom"), ("Tom", "tom"), ("Anna", "anna"),
                                                  ("Lena", "lena")], rows
assert inspect(engine).has_table("served_guests")

with SessionLocal(info={"owner_id": 1}) as db:
    first, second = db.scalars(select(CookLog).order_by(CookLog.cooked_on)).all()
    assert first.guests == "Anna, tom" and second.guests == "Tom", (first.guests, second.guests)
    plan = db.scalar(select(MealPlan))
    assert plan.guests == "Anna, Lena"
    # filtering is exact on the name, not a substring ("Ann" doesn't match "Anna")
    assert db.scalars(select(CookLog).where(CookLog.served.any(ServedGuest.name_key == "tom"))).all() == [first, second]
    assert not db.scalars(select(CookLog).where(CookLog.served.any(ServedGuest.name_key == "ann"))).all()
    # writing replaces the people and keeps the old text column in step
    first.guests = " Lena ,lena, Max"
    db.commit()
    assert first.guests == "Lena, Max" and first.guests_text == "Lena, Max"
    assert db.scalar(select(text("count(*)")).select_from(ServedGuest.__table__)
                     .where(ServedGuest.cook_log_id == first.id)) == 2
    try:
        select(CookLog).where(CookLog.guests != "")
    except TypeError:
        pass
    else:
        raise AssertionError("comparing CookLog.guests in SQL should raise")
    db.delete(first)
    db.commit()
    assert not db.scalars(select(ServedGuest).where(ServedGuest.cook_log_id == first.id)).all()

# the guest book reads the migrated rows
c = TestClient(app)
t = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
c.post("/login", data={"csrf": t, "username": "philipp", "password": "pass-pass"})
book = c.get("/guests").text
assert "Anna" in book and "Lena" in book and "Tom" in book, book[-2000:]
assert "Pumpkin soup" in c.get("/guests/Tom").text

# a second start is a no-op
from app.db import init_db  # noqa: E402
init_db()
with engine.connect() as conn:
    assert conn.execute(text("SELECT count(*) FROM served_guests")).scalar() == 3  # Tom + Anna, Lena
print("migrations: all good")

# rows that only have the old text (a pre-v1.18 backup restored, or an older image after a rollback) are picked up
from app.db import backfill_served_guests  # noqa: E402
with engine.begin() as conn:
    conn.execute(text("DELETE FROM served_guests"))
    assert backfill_served_guests(conn) == 3 and backfill_served_guests(conn) == 0
print("backfill: all good")
