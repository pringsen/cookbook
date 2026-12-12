"""Check every AI feature against the real Anthropic API, without touching your cookbook.

On the NAS (TrueNAS: Apps > cookbook > Shell, or `docker exec -it <app container> sh`):

    python -m app.ai_check              # uses ANTHROPIC_API_KEY, else the key saved under Settings
    python -m app.ai_check --model claude-sonnet-5-5

It reads the key (and model) from the environment or from the app's settings table, then runs each feature
on a throwaway SQLite database in a temp folder: link import, photo import, kitchen review, twists, "Serve
with" ideas, recipe drafts and the 5-day meal plan. About 7 short API calls. Prints ok/FAIL per feature and
exits 1 if any failed.
"""
import argparse
import os
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

SAMPLE = """Lemon garlic pasta (serves 2)
Ingredients: 200 g spaghetti, 2 garlic cloves, 1 lemon (zest and juice), 30 g butter, 40 g parmesan, salt, pepper.
1. Cook the spaghetti in salted water. 2. Melt the butter, fry the sliced garlic for 1 minute.
3. Toss the pasta with butter, lemon zest and juice, a splash of pasta water and the parmesan. Season."""


def saved_settings() -> dict:
    """The AI key and model from the real database (read only), before the app is pointed at a temp one."""
    from sqlalchemy import create_engine, text
    data_dir = Path(os.environ.get("DATA_DIR", "/data"))
    url = os.environ.get("DATABASE_URL") or f"sqlite:///{data_dir / 'cookbook.db'}"
    try:
        eng = create_engine(url)
        with eng.connect() as c:
            rows = c.execute(text("SELECT key, value FROM settings WHERE key IN ('anthropic_api_key', 'ai_model')"))
            out = dict(rows.all())
        eng.dispose()
        return out
    except Exception as e:  # noqa: BLE001  no database here: the key must come from the environment
        print(f"(could not read the app's settings: {e.__class__.__name__})")
        return {}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--model", default="")
    args = ap.parse_args()
    stored = saved_settings()
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip() or stored.get("anthropic_api_key", "")
    if not key:
        print("No API key: set ANTHROPIC_API_KEY or save one under Settings first.")
        return 2

    tmp = tempfile.mkdtemp(prefix="cookbook-ai-check-")
    os.environ["DATA_DIR"] = tmp
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp}/check.db"
    from PIL import Image, ImageDraw, ImageFont

    from . import ai, auth, autoplan, config, kitchen, meals
    from .db import Recipe, SessionLocal, User, bind_owner, init_db
    model = args.model or os.environ.get("AI_MODEL", "").strip() or stored.get("ai_model", "") or config.DEFAULT_AI_MODEL
    print(f"Model {model}, key ending …{key[-4:]}, scratch database in {tmp}\n")
    init_db()

    curry = Recipe(title="Chicken curry", servings=4, prep_minutes=15, cook_minutes=35,
                   ingredients="600 g chicken breast\n2 onions\n3 garlic cloves\n2 tbsp curry powder\n"
                               "400 g chopped tomatoes\n200 ml cream\n2 tbsp oil",
                   instructions="Fry the onions in the oil.\nAdd garlic, curry powder and chicken.\n"
                                "Add tomatoes and simmer 30 minutes.\nStir in the cream.")

    def link_import():
        d = ai.extract_from_text(key, model, SAMPLE, "https://example.com/lemon-pasta")
        assert d.title and len(d.ingredients) >= 4 and d.instructions, d
        return f"{d.title!r}, {len(d.ingredients)} ingredients, {len(d.instructions)} steps"

    def photo_import():
        img = Image.new("RGB", (1100, 700), "white")
        font = ImageFont.load_default(size=26)
        ImageDraw.Draw(img).multiline_text((40, 40), SAMPLE.replace(", ", ",\n   ", 3), fill="black", font=font)
        import io
        buf = io.BytesIO()
        img.save(buf, "JPEG")
        d = ai.extract_from_images(key, model, [buf.getvalue()])
        assert d.title and len(d.ingredients) >= 3, d
        return f"{d.title!r}, {len(d.ingredients)} ingredients"

    def review():
        data = ai.review_recipe(key, model, kitchen.ai_text(curry))
        assert data.get("verdict") and isinstance(data.get("notes"), list), data
        return f"verdict {data['verdict']!r}, {len(data['notes'])} notes"

    def twists():
        tw = ai.suggest_twists(key, model, kitchen.ai_text(curry), [])
        assert tw and all(t.get("title") and t.get("edits") for t in tw), tw
        for t in tw:   # the edits must apply to the recipe's lines
            kitchen.apply_edits(curry.ingredients.splitlines(), [e for e in t["edits"] if e.get("list") == "ingredients"])
        return ", ".join(t["title"] for t in tw)

    def serve_with():
        ideas = ai.suggest_pairings(key, model, meals.ai_context(curry), [])
        assert ideas and all(i.get("title") for i in ideas), ideas
        return ", ".join(i["title"] for i in ideas)

    def draft():
        d = ai.draft_recipe(key, model, "Cucumber raita", "cooling side", meals.ai_context(curry), 4)
        assert d.ingredients and d.instructions, d
        return f"{len(d.ingredients)} ingredients, {len(d.instructions)} steps"

    def meal_plan():
        with SessionLocal() as db:
            u = User(username="check", password_hash=auth.hash_password("check-check"), is_admin=True)
            db.add(u)
            db.flush()
            bind_owner(db, u.id)
            for title, ing, mins in [("Spaghetti al limone", "250 g spaghetti\n1 lemon", 15),
                                     ("Lentil dal", "250 g red lentils\n1 onion", 30),
                                     ("Pumpkin soup", "1 pumpkin\n400 ml coconut milk", 45),
                                     ("Beef stew", "1.2 kg beef\n500 ml red wine", 200),
                                     ("Mushroom risotto", "300 g risotto rice\n300 g mushrooms", 40),
                                     ("Omelette", "3 eggs\n20 g butter", 10)]:
                db.add(Recipe(title=title, ingredients=ing, instructions="Cook.", cook_minutes=mins))
            db.commit()
            st = autoplan.plan(db, autoplan.new_state(date.today() + timedelta(days=1), "AT"), "AT", key, model)
            picked = [d.get("recipe_id") for d in st["days"]]
            assert all(picked), st["days"]
            return f"{len(picked)} days planned; {st.get('summary', '')[:80]}"

    failed = 0
    for name, fn in [("Link import", link_import), ("Photo import", photo_import), ("Kitchen review", review),
                     ("Twists", twists), ("Serve with ideas", serve_with), ("Recipe draft", draft),
                     ("5-day meal plan", meal_plan)]:
        t = time.monotonic()
        try:
            result = fn()
            print(f"ok    {name:18} {time.monotonic() - t:5.1f} s  {result}")
        except Exception as e:  # noqa: BLE001  report and go on with the next feature
            failed += 1
            print(f"FAIL  {name:18} {time.monotonic() - t:5.1f} s  {e.__class__.__name__}: {str(e)[:300]}")
    print(f"\n{7 - failed} of 7 AI features work with this key and model.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
