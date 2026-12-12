"""One recipe (id 1) with six versions from different sources: edit, kitchen review, Claude, pre-v1.8."""
from app.db import *  # noqa: F403
from PIL import Image

from app import auth, config

init_db()
config.ensure_dirs()
Image.new("RGB", (40, 30), (200, 120, 60)).save(config.UPLOAD_DIR / "curry.jpg")  # the photo a copy duplicates
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("demo-demo"), is_admin=True)
    db.add(ph); db.flush()
    bind_owner(db, ph.id)
    db.add(Setting(key="anthropic_api_key", value="sk-demo"))
    r = Recipe(title="Weeknight chicken curry", servings=4, prep_minutes=15, cook_minutes=35, rating=4, image="curry.jpg",
      description="Mild, creamy and on the table in under an hour.", tags="chicken, indian, weeknight",
      ingredients="600 g chicken breast, in cubes\n2 onions, chopped\n3 garlic cloves\n1 thumb ginger\n2 tbsp curry powder\n1 tsp ground cumin\n400 g chopped tomatoes (1 tin)\n200 ml cream\n1 tsp salt\n2 tbsp oil\nFresh coriander",
      instructions="Heat the oil and fry the onions for 3 minutes.\nAdd garlic, ginger and the chicken and fry until no longer pink.\nAdd tomatoes, curry powder, cumin and salt, then simmer for 30 minutes.\nStir in the cream and heat through.\nServe with rice and coriander.",
      created_by_id=ph.id)
    db.add(r); db.commit()

from datetime import datetime
from sqlalchemy import select, delete
from app.db import *  # noqa: F403
from app.actions import recipe_change
ING1 = "300 g chicken breast, in cubes\n1 onion, chopped\n2 garlic cloves\n1 thumb ginger\n1 tbsp curry powder\n1/2 tsp ground cumin\n200 g chopped tomatoes\n100 ml cream\n1/2 tsp salt\n1 tbsp oil\nFresh coriander"
ING2 = "600 g chicken breast, in cubes\n2 onions, chopped\n3 garlic cloves\n1 thumb ginger\n2 tbsp curry powder\n1 tsp ground cumin\n400 g chopped tomatoes (1 tin)\n200 ml cream\n1 tsp salt\n2 tbsp oil\nFresh coriander"
ST1 = "Heat the oil and fry the onions for 3 minutes.\nAdd garlic, ginger and the chicken and fry until no longer pink.\nAdd tomatoes, curry powder, cumin and salt, then simmer for 30 minutes.\nStir in the cream and heat through.\nServe with rice and coriander."
ING4 = ING2.replace("chicken breast", "boneless chicken thighs")
ST4 = "Heat the oil and fry the onions for 10–12 minutes, until deep golden.\nAdd garlic and ginger, fry 1 minute, then add the curry powder and cumin and fry 1 more minute.\nAdd the chicken, tomatoes and salt, then simmer for 30 minutes.\nStir in the cream and heat through.\nServe with rice and coriander."
with SessionLocal() as db:
    u = db.scalars(select(User)).first()
    bind_owner(db, u.id)
    db.execute(delete(RecipeVersion))
    r = db.get(Recipe, 1)
    r.source_url = "https://www.bbcgoodfood.com/recipes/easy-chicken-curry"
    r.created_at = datetime(2026, 11, 27, 19, 48)
    r.servings, r.cook_minutes, r.description = 2, 35, ""
    r.ingredients, r.instructions = ING1, ST1
    db.commit()
    def step(when, reason, src, fn, author=u):
        with recipe_change(db, r, reason, src, author):
            fn()
        db.flush()
        v = db.scalars(select(RecipeVersion).order_by(RecipeVersion.id.desc())).first()
        v.created_at = when
        db.commit()
    def c1():
        r.servings, r.ingredients = 4, ING2
    step(datetime(2026, 11, 27, 19, 51), "Before editing", "", c1, None)   # a pre-v1.8 row
    def c2():
        r.description = "Mild, creamy and on the table in under an hour."
    step(datetime(2026, 11, 27, 20, 3), "Edited", "edit", c2)
    def c3():
        r.ingredients, r.instructions = ING4, ST4
    step(datetime(2026, 11, 28, 17, 55), "Kitchen review: Use thighs; Brown the onions; Bloom the spices", "review", c3)
    def c4():
        r.ingredients = ING4.replace("200 ml cream", "200 ml coconut milk")
        r.instructions = ST4.replace("Stir in the cream", "Stir in the coconut milk")
        r.cook_minutes = 45
    step(datetime(2026, 11, 28, 18, 10), "Edited", "edit", c4)
    def c5():
        r.ingredients = r.ingredients.replace("2 tbsp oil\n", "2 tbsp oil\n1 tsp garam masala\n")
        r.instructions = r.instructions.replace("Serve with rice", "Finish with the garam masala and serve with rice")
    step(datetime(2026, 11, 29, 6, 42), "More aromatic: garam masala to finish", "claude", c5)
    print(db.query(RecipeVersion).count())
