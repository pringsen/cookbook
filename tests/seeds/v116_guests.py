"""A database as v1.16 left it: no Alembic yet (no alembic_version table), no served_guests table, and who was
at the table kept as comma text in cook_logs.guests and meal_plan.guests."""
from datetime import date, timedelta

from sqlalchemy import text

from app import auth
from app.db import *

init_db()
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    db.add(ph)
    db.flush()
    bind_owner(db, ph.id)
    soup = Recipe(title="Pumpkin soup", ingredients="1 pumpkin", instructions="Cook.")
    db.add(soup)
    db.flush()
    db.add_all([CookLog(recipe_id=soup.id, cooked_on=date(2026, 10, 3)),
                CookLog(recipe_id=soup.id, cooked_on=date(2026, 11, 7)),
                MealPlan(day=date.today() + timedelta(days=2), meal="dinner", recipe_id=soup.id)])
    db.commit()
with engine.begin() as conn:
    conn.execute(text("DROP TABLE served_guests"))
    conn.execute(text("DROP TABLE alembic_version"))
    conn.execute(text("UPDATE cook_logs SET guests = 'Anna,  tom, anna' WHERE cooked_on = '2026-10-03'"))
    conn.execute(text("UPDATE cook_logs SET guests = 'Tom' WHERE cooked_on = '2026-11-07'"))
    conn.execute(text("UPDATE meal_plan SET guests = 'Anna, Lena'"))
print("seeded a v1.16 database")
