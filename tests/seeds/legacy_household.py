"""A household database as it looked before cookbooks were per person (before v1.11): two users, recipes, a meal,
a cookbook, plan, shopping and calendar rows with no owner, and the old shared setting keys. test_multi_user.py
then checks that starting the app hands all of it to the admin."""
from datetime import date
from sqlalchemy import text

from app.db import *  # noqa: F403
from app import auth
init_db()
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    anna = User(username="anna", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
    db.add_all([ph, anna]); db.flush()
    bind_owner(db, ph.id)  # today's ownership guard needs an owner; the owners are wiped again below
    db.add(Setting(key="pantry_staples", value="salt, pepper, saffron"))
    db.add(Setting(key="kiosk_token", value="old-kiosk-token"))
    book = Cookbook(name="Weeknights")
    curry = Recipe(title="Chicken curry", servings=4, ingredients="600 g chicken\n2 onions\n200 ml cream",
                   instructions="Fry onions.\nAdd chicken.\nSimmer.", created_by_id=ph.id, tags="curry")
    rice = Recipe(title="Basmati rice", servings=4, ingredients="300 g rice\n600 ml water", instructions="Cook.")
    meal = Recipe(title="Curry night", kind="meal", servings=4)
    db.add_all([book, curry, rice, meal]); db.flush()
    curry.cookbooks.append(book)
    meal.parts.append(MealPart(recipe_id=curry.id, role="Main", position=0))
    meal.parts.append(MealPart(recipe_id=rice.id, role="Side", position=1))
    db.add(Pairing(recipe_id=curry.id, side_id=rice.id, role="Side"))
    db.add(RecipeVersion(recipe_id=curry.id, reason="Edited", source="edit", title="Chicken curry", ingredients="500 g chicken"))
    db.add(CookLog(recipe_id=curry.id, cooked_on=date.today(), guests="Anna", user_id=anna.id))
    db.add(MealPlan(day=date.today(), meal="dinner", recipe_id=curry.id))
    db.add(ShoppingItem(name="quinoa", quantity=1, unit="l"))
    db.commit()
with engine.begin() as conn:  # back to the pre-v1.11 shape: nobody owns anything yet
    for table in OWNED_TABLES:
        conn.execute(text(f"UPDATE {table} SET owner_id = NULL"))
print("seeded the pre-v1.11 household")
