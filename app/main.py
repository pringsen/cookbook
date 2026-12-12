import calendar as cal
import io
import json
import logging
import secrets
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, unquote

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from sqlalchemy import func, or_, select
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from . import ai, autoplan, backup, bread, config, google, guests, history, importer, kitchen, meals, oauth, pantry, photos
from .actions import add_recipe_to_shopping, add_to_shopping, drop_stale_suggestions, recipe_change
from . import ingredients as ing
from .auth import hash_password, verify_password
from .db import (
    ROLES, ApiToken, CookLog, Cookbook, Guest, MealPart, MealPlan, OwnershipError, Pairing, Recipe, RecipeReview,
    RecipeVersion, SessionLocal, Setting, ShoppingItem, Twist, User,
    bind_owner, get_setting, init_db, owner_of, set_setting, user_key,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("cookbook")

BASE = Path(__file__).parent
MEALS = ["breakfast", "lunch", "dinner", "snack"]

config.ensure_dirs()
for _attempt in range(30):  # the database container may still be starting
    try:
        init_db()
        break
    except Exception as e:  # noqa: BLE001
        log.warning("Database not ready (%s), retrying…", e.__class__.__name__)
        import time
        time.sleep(2)
else:
    raise SystemExit("Could not connect to the database. Check DATABASE_URL / POSTGRES_PASSWORD.")



@asynccontextmanager
async def lifespan(_app):
    backup.scheduler.start()   # nightly backups (app/backup.py)
    yield
    backup.scheduler.stop()


app = FastAPI(title="Cookbook", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    SessionMiddleware, secret_key=config.secret_key(), session_cookie="cookbook_session",
    max_age=60 * 60 * 24 * 60, same_site="lax", https_only=config.SECURE_COOKIES,
)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
app.mount("/media", StaticFiles(directory=config.UPLOAD_DIR), name="media")
templates = Jinja2Templates(directory=BASE / "templates")


# ---------------------------------------------------------------- helpers

def fmt_minutes(m):
    if not m:
        return ""
    h, mi = divmod(int(m), 60)
    return f"{h} h {mi} min" if h and mi else (f"{h} h" if h else f"{mi} min")


def history_when(t: datetime) -> str:
    """A stored (UTC) time as local time: 'Today, 07:42', 'Yesterday, 19:10', '27 Nov, 21:03', '3 Mar 2025'."""
    local = t.replace(tzinfo=timezone.utc).astimezone() if t.tzinfo is None else t.astimezone()
    today = datetime.now().astimezone().date()
    hm = local.strftime("%H:%M")
    if local.date() == today:
        return f"Today, {hm}"
    if local.date() == today - timedelta(days=1):
        return f"Yesterday, {hm}"
    if local.year == today.year:
        return f"{local.day} {local.strftime('%b')}, {hm}"
    return f"{local.day} {local.strftime('%b %Y')}"


def build_info() -> dict:
    """The build this server runs, for the page footer: 'Cookbook 1.12 · Build 42 · 3f9c2ab · 1 Dec 2026'."""
    parts = [f"Cookbook {config.APP_VERSION}"]
    if config.BUILD_NUMBER:
        parts.append(f"Build {config.BUILD_NUMBER}")
    if config.BUILD_SHA:
        parts.append(config.BUILD_SHA)
    built = None
    if config.BUILD_DATE:
        try:
            built = datetime.fromisoformat(config.BUILD_DATE.replace("Z", "+00:00"))
            parts.append(f"{built.day} {built.strftime('%b %Y')}")
        except ValueError:
            parts.append(config.BUILD_DATE)
    if not (config.BUILD_NUMBER or config.BUILD_SHA):
        parts.append("local build")
    title = f"Built {built.strftime('%Y-%m-%d %H:%M')} UTC from commit {config.BUILD_SHA}" if built and config.BUILD_SHA else ""
    return {"label": " · ".join(parts), "title": title}


BUILD = build_info()

templates.env.filters["minutes"] = fmt_minutes
templates.env.globals["BUILD"] = BUILD
templates.env.filters["history_when"] = history_when
templates.env.filters["qty"] = ing.fmt_qty
templates.env.globals["is_header"] = ing.is_header
templates.env.globals["header_text"] = ing.header_text
templates.env.globals["amount"] = ing.display_amount
templates.env.filters["grams"] = bread.g
templates.env.globals["ROLES"] = ROLES
templates.env.globals["cooked_ago"] = pantry.ago
templates.env.globals["guest_names"] = guests.split_names
templates.env.globals["GUEST_KIND"] = guests.KIND_LABEL
templates.env.globals["GUEST_ICON"] = guests.ICON
templates.env.globals["meal_minutes"] = meals.meal_minutes
templates.env.globals["IMPACT"] = kitchen.IMPACT_LABEL
templates.env.globals["twist_change_label"] = kitchen.twist_change_label


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


@app.exception_handler(Redirect)
async def _redirect_handler(request: Request, exc: Redirect):
    return RedirectResponse(exc.url, status_code=303)


def go(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def flash(request: Request, msg: str, kind: str = "ok") -> None:
    request.session.setdefault("flash", []).append([kind, msg])


def csrf_token(request: Request) -> str:
    tok = request.session.get("csrf")
    if not tok:
        tok = request.session["csrf"] = secrets.token_urlsafe(24)
    return tok


async def read_form(request: Request):
    form = await request.form()
    sent = form.get("csrf") or request.headers.get("x-csrf-token")
    if not sent or not secrets.compare_digest(str(sent), request.session.get("csrf", "")):
        raise HTTPException(400, "Your session expired. Go back, reload the page and try again.")
    return form


def db_session():
    return SessionLocal()


def current_user(request: Request, db) -> User:
    uid = request.session.get("uid")
    user = db.get(User, uid) if uid else None
    if user is not None and user.status != "active":  # e.g. a Google sign-up that is waiting for approval
        request.session.pop("uid", None)
        user = None
    if not user:
        if not db.scalar(select(func.count(User.id))):
            raise Redirect("/setup")
        raise Redirect("/login?next=" + quote(request.url.path, safe="/"))
    bind_owner(db, user.id)  # from here on this session only sees and changes this person's cookbook
    return user


def render(request: Request, name: str, ctx: dict | None = None, status: int = 200, user=None):
    ctx = dict(ctx or {})
    ctx["request"] = request
    ctx["user"] = user
    ctx["csrf"] = csrf_token(request)
    ctx["flashes"] = request.session.pop("flash", [])
    ctx["today"] = date.today()
    ctx.setdefault("mode", display_mode(request))
    ctx["google_login"] = google.enabled()
    ctx["google_setup"] = google.enabled() and bool(config.GOOGLE_ALLOWED_EMAILS)
    ctx["ai_blocked"] = bool(user and not user.ai_allowed)
    ctx["pending_count"] = google.pending_count() if user and user.is_admin else 0
    return templates.TemplateResponse(request, name, ctx, status_code=status)


DISPLAY_MODES = ("standard", "tablet", "epaper")


def display_mode(request: Request) -> str:
    """Per-device display mode, kept in a cookie so a kitchen tablet and a phone can differ."""
    m = request.query_params.get("display") or request.cookies.get("cookbook_display", "standard")
    return m if m in DISPLAY_MODES else "standard"


def to_int(v, default=None):
    try:
        return int(str(v).strip()) if v not in (None, "") else default
    except ValueError:
        return default


def _float(v):
    try:
        return float(str(v).replace(",", ".")) if v not in (None, "") else None
    except ValueError:
        return None


def to_date(v, default=None):
    try:
        return date.fromisoformat(str(v)) if v else default
    except ValueError:
        return default


def save_image(data: bytes) -> str:
    """Store an uploaded image (resized, EXIF-rotated) and return its file name."""
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    img.thumbnail((1600, 1600))
    name = f"{uuid.uuid4().hex}.jpg"
    img.save(config.UPLOAD_DIR / name, "JPEG", quality=85)
    return name


def copy_image(name: str) -> str:
    """A copy of an uploaded photo under a new name (so deleting one recipe keeps the other's photo)."""
    if not name or "/" in name or ".." in name:
        return ""
    src = config.UPLOAD_DIR / name
    if not src.is_file():
        return ""
    new = f"{uuid.uuid4().hex}{src.suffix}"
    try:
        (config.UPLOAD_DIR / new).write_bytes(src.read_bytes())
    except OSError:
        return ""
    return new


def delete_image(name: str) -> None:
    if name and "/" not in name and ".." not in name:
        try:
            (config.UPLOAD_DIR / name).unlink(missing_ok=True)
        except OSError:
            pass


def ai_settings(db) -> tuple[str, str]:
    """The Anthropic key and model. The key is "" for a person the admin hasn't allowed to use AI."""
    key = config.ANTHROPIC_API_KEY or get_setting(db, "anthropic_api_key")
    uid = owner_of(db)
    if uid is not None:
        who = db.get(User, uid)
        if who is not None and not who.ai_allowed:
            key = ""
    model = config.AI_MODEL or get_setting(db, "ai_model") or config.DEFAULT_AI_MODEL
    return key, model


def week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


# ---------------------------------------------------------------- auth

@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/setup", response_class=HTMLResponse)
def setup_form(request: Request):
    with db_session() as db:
        if db.scalar(select(func.count(User.id))):
            return go("/login")
    return render(request, "setup.html")


@app.post("/setup")
async def setup_submit(request: Request):
    form = await read_form(request)
    with db_session() as db:
        if db.scalar(select(func.count(User.id))):
            return go("/login")
        username = str(form.get("username", "")).strip().lower()
        pw = str(form.get("password", ""))
        if not username or len(pw) < 8:
            flash(request, "Choose a username and a password with at least 8 characters.", "error")
            return go("/setup")
        u = User(username=username, display_name=str(form.get("display_name", "")).strip(),
                 password_hash=hash_password(pw), is_admin=True)
        db.add(u)
        db.commit()
        request.session["uid"] = u.id
    flash(request, "Welcome! Your cookbook is ready.")
    return go("/")


@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request, next: str = "/"):
    with db_session() as db:
        if not db.scalar(select(func.count(User.id))):
            return go("/setup")
        signup = google.signup_settings(db)["mode"] if google.enabled() else "closed"
        admin = google.admin_name(db)
    return render(request, "login.html", {"next": next, "signup_mode": signup, "admin_name": admin,
                                          "show_password": request.query_params.get("password") == "1"})


@app.post("/login")
async def login_submit(request: Request):
    form = await read_form(request)
    nxt = str(form.get("next") or "/")
    if not nxt.startswith("/") or nxt.startswith("//"):
        nxt = "/"
    username = str(form.get("username", "")).strip().lower()
    ip = request.client.host if request.client else "?"
    if login_blocked(ip, username):
        flash(request, "Too many wrong passwords. Wait 15 minutes and try again.", "error")
        return go("/login?password=1&next=" + quote(nxt, safe=""))
    with db_session() as db:
        u = db.scalar(select(User).where(User.username == username))
        if not u or u.status != "active" or not verify_password(str(form.get("password", "")), u.password_hash):
            login_failed(ip, username)
            flash(request, "Wrong username or password.", "error")
            return go("/login?password=1&next=" + quote(nxt, safe=""))
        request.session["uid"] = u.id
    return go(nxt)


# Wrong passwords per address and per username in the last 15 minutes. Matters once the app is reachable
# from the internet (Claude connector). In memory: a restart resets it.
_FAILS: dict[str, list[float]] = {}
FAIL_WINDOW, FAIL_LIMIT_IP, FAIL_LIMIT_USER = 15 * 60, 10, 30


def _recent(key: str) -> list[float]:
    import time
    cutoff = time.time() - FAIL_WINDOW
    hits = [t for t in _FAILS.get(key, []) if t > cutoff]
    if hits:
        _FAILS[key] = hits
    else:
        _FAILS.pop(key, None)
    return hits


def login_blocked(ip: str, username: str) -> bool:
    return len(_recent("ip:" + ip)) >= FAIL_LIMIT_IP or len(_recent("user:" + username)) >= FAIL_LIMIT_USER


def login_failed(ip: str, username: str) -> None:
    import time
    for key in ("ip:" + ip, "user:" + username):
        _FAILS.setdefault(key, []).append(time.time())


@app.post("/logout")
async def logout(request: Request):
    await read_form(request)
    request.session.clear()
    return go("/login")


# ---------------------------------------------------------------- home

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        today = date.today()
        ws = week_start(today)
        plan = db.scalars(select(MealPlan).where(MealPlan.day >= today, MealPlan.day < today + timedelta(days=7))
                          .order_by(MealPlan.day)).all()
        recent = db.scalars(select(Recipe).order_by(Recipe.created_at.desc()).limit(8)).all()
        cooked = db.scalars(select(CookLog).order_by(CookLog.cooked_on.desc(), CookLog.id.desc()).limit(6)).all()
        counts = {
            "recipes": db.scalar(select(func.count(Recipe.id))),
            "cookbooks": db.scalar(select(func.count(Cookbook.id))),
            "shopping": db.scalar(select(func.count(ShoppingItem.id)).where(ShoppingItem.checked.is_(False))),
        }
        plan_sorted = sorted(plan, key=lambda p: (p.day, MEALS.index(p.meal) if p.meal in MEALS else 9))
        return render(request, "home.html", {"admin_name": google.admin_name(db), "plan": plan_sorted, "recent": recent, "cooked": cooked,
                                             "counts": counts, "week": ws}, user=user)


# ---------------------------------------------------------------- recipes

@app.get("/recipes", response_class=HTMLResponse)
def recipe_list(request: Request, q: str = "", tag: str = "", fav: int = 0, sort: str = "title", kind: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        stmt = select(Recipe)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(Recipe.title.ilike(like), Recipe.tags.ilike(like),
                                  Recipe.ingredients.ilike(like), Recipe.description.ilike(like)))
        if tag:
            stmt = stmt.where(Recipe.tags.ilike(f"%{tag}%"))
        if fav:
            stmt = stmt.where(Recipe.favorite.is_(True))
        if kind in ("bread", "meal"):
            stmt = stmt.where(Recipe.kind == kind)
        order = {"new": Recipe.created_at.desc(), "rating": Recipe.rating.desc().nulls_last()}.get(sort, Recipe.title)
        recipes = db.scalars(stmt.order_by(order, Recipe.title)).all()
        if tag:  # exact tag match after the coarse SQL filter
            recipes = [r for r in recipes if tag.lower() in (t.lower() for t in r.tag_list)]
        all_tags = sorted({t for r in db.scalars(select(Recipe)).all() for t in r.tag_list}, key=str.lower)
        return render(request, "recipes.html", {"recipes": recipes, "q": q, "tag": tag, "fav": fav,
                                                "sort": sort, "all_tags": all_tags, "kind": kind}, user=user)


# ---------------------------------------------------------------- search by ingredient + quick find

PANTRY_COOKIE = "cookbook_pantry"


@app.get("/pantry", response_class=HTMLResponse)
def pantry_page(request: Request, have: str | None = None, add: str = "", remove: str = ""):
    """"What can I cook?": the person lists what they have, recipes come back sorted by what's missing."""
    with db_session() as db:
        user = current_user(request, db)
        terms = pantry.terms_from(unquote(request.cookies.get(PANTRY_COOKIE, "")) if have is None else have)
        if add or remove:  # chip added or removed: clean URL, remember on this device
            terms = [t for t in terms + [t for t in pantry.terms_from(add) if t not in terms]
                     if t != remove.strip().lower()]
            resp = go("/pantry?have=" + quote(", ".join(terms)))
        else:
            tiers, more = pantry.cook_from(db, terms)
            vocab = [n for n, _ in pantry.vocabulary(db)]
            have_words = [" ".join(pantry.words(t)) for t in terms]
            common = [n for n in vocab if " ".join(pantry.words(n)) not in have_words][:8]
            resp = render(request, "pantry.html", {
                "have": terms, "have_str": ", ".join(terms), "tiers": tiers, "more": more, "vocab": vocab,
                "common": common, "staples": pantry.staples(db), "cooked": pantry.last_cooked(db)}, user=user)
        resp.set_cookie(PANTRY_COOKIE, quote(", ".join(terms)), max_age=60 * 60 * 24 * 30, samesite="lax",
                        httponly=True, secure=config.SECURE_COOKIES)
        return resp


@app.post("/pantry/shopping")
async def pantry_shopping(request: Request):
    """Put what a recipe still needs (given what the person has) on the shopping list."""
    form = await read_form(request)
    terms = pantry.terms_from(str(form.get("have", "")))
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, to_int(form.get("rid")) or 0)
        m = pantry.match_recipe(r, [pantry.words(t) for t in terms], terms,
                                [pantry.words(s) for s in pantry.staples(db)])
        for line in m.missing:
            add_to_shopping(db, line, 1.0, r.title)
        db.commit()
        n = len(m.missing)
        flash(request, f"Added {n} item{'s' if n != 1 else ''} for {r.title} to the shopping list.")
    return go("/pantry?have=" + quote(", ".join(terms)))


@app.post("/settings/pantry")
async def settings_pantry(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        key = user_key(pantry.STAPLES_KEY, user.id)
        if form.get("reset"):
            set_setting(db, key, "")
        else:
            set_setting(db, key, ", ".join(pantry.terms_from(str(form.get("staples", "")))))
        db.commit()
    flash(request, "Pantry staples saved.")
    return go(str(form.get("next") or "/settings#pantry"))


@app.get("/search.json")
def search_json(request: Request, q: str = ""):
    """Results for the quick find palette (press / on any page)."""
    with db_session() as db:
        current_user(request, db)
        return JSONResponse(pantry.quick_find(db, q[:100], date.today()))


def my_recipe_id(db, rid) -> int | None:
    """rid if it is one of this person's recipes, else None (for ids that come from a form)."""
    return rid if rid and db.get(Recipe, rid) else None


def cookbook_or_404(db, bid: int) -> Cookbook:
    b = db.get(Cookbook, bid)
    if not b:
        raise HTTPException(404, "Cookbook not found")
    return b


def recipe_or_404(db, rid: int) -> Recipe:
    r = db.get(Recipe, rid)
    if not r:
        raise HTTPException(404, "Recipe not found")
    return r


def dish_choices(db, exclude: int | None = None) -> list[Recipe]:
    """Recipes that can be a part of a meal (anything but meals)."""
    return [r for r in db.scalars(select(Recipe).where(Recipe.kind != "meal").order_by(Recipe.title)).all()
            if r.id != exclude]


def meal_context(db, meal_id, pairing_id=None, role: str = "") -> dict:
    """Template context for a recipe written for a meal ("Write a new dish" / "Create recipe" from an idea)."""
    meal = db.get(Recipe, meal_id) if meal_id else None
    pairing = my_pairing(db, pairing_id)
    if meal and meal.kind != "meal":
        # an idea on a normal recipe: the new recipe becomes its "Serve with" dish
        return {"pair_for": meal, "pairing": pairing, "for_meal": None, "role": role or (pairing.role if pairing else "Side")}
    return {"for_meal": meal, "pairing": pairing, "pair_for": None,
            "role": role if role in ROLES else (pairing.role if pairing else "Side")}


@app.get("/recipes/new", response_class=HTMLResponse)
def recipe_new(request: Request, cookbook: int | None = None, kind: str = "standard", meal: int | None = None,
               role: str = "", pairing: int | None = None, title: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        draft = importer.RecipeDraft(title=title) if title else None
        return render(request, "recipe_form.html", {
            "recipe": None, "draft": draft, "cookbooks": cookbooks,
            "selected_cookbooks": {cookbook} if cookbook else set(),
            "kind": kind if kind in ("bread", "meal") else "standard", "bread_spec": bread.default_spec(),
            "dishes": dish_choices(db), **meal_context(db, meal, pairing, role)}, user=user)


def apply_form(db, r: Recipe, form) -> None:
    r.title = str(form.get("title", "")).strip()[:300] or "Untitled recipe"
    r.description = str(form.get("description", "")).strip()
    r.servings = to_int(form.get("servings"))
    r.prep_minutes = to_int(form.get("prep_minutes"))
    r.cook_minutes = to_int(form.get("cook_minutes"))
    r.ingredients = "\n".join(ing.lines(str(form.get("ingredients", ""))))
    r.instructions = "\n".join(ing.lines(str(form.get("instructions", ""))))
    r.notes = str(form.get("notes", "")).strip()
    r.tags = ", ".join(t.strip() for t in str(form.get("tags", "")).split(",") if t.strip())[:500]
    r.source_url = str(form.get("source_url", "")).strip()[:1000]
    r.rating = to_int(form.get("rating"))
    kind = form.get("kind")
    r.kind = kind if kind in ("bread", "meal") else "standard"
    if r.kind == "meal":
        r.ingredients = ""  # the parts hold the ingredients
        r.serve_at = str(form.get("serve_at", "")).strip()[:5] if meals.parse_time(str(form.get("serve_at", ""))) else ""
        set_parts(db, r, form)
    elif r.parts:
        r.parts.clear()
    if r.kind == "bread":
        spec = bread.from_form(form)
        res = bread.compute(spec)
        r.bread = bread.dump(spec)
        r.servings = spec["pieces"]
        r.ingredients = bread.ingredients_text(res)  # totals, for search / shopping list / cook mode
    ids = [to_int(x) for x in form.getlist("cookbooks")]
    r.cookbooks = list(db.scalars(select(Cookbook).where(Cookbook.id.in_([i for i in ids if i])))) if ids else []


def set_parts(db, meal: Recipe, form) -> None:
    """Replace a meal's parts with the rows of the editor (role, recipe, optional servings)."""
    roles, rids, srv = form.getlist("part_role"), form.getlist("part_recipe"), form.getlist("part_servings")
    rows = []
    for i, rid in enumerate(rids):
        rid = to_int(rid)
        dish = db.get(Recipe, rid) if rid else None
        if not dish or dish.kind == "meal" or dish.id == meal.id:
            continue
        role = str(roles[i]) if i < len(roles) and str(roles[i]) in ROLES else "Side"
        rows.append((dish.id, role, to_int(srv[i]) if i < len(srv) else None))
    meal.parts.clear()
    db.flush()
    for pos, (rid, role, s) in enumerate(rows):
        meal.parts.append(MealPart(recipe_id=rid, role=role, position=pos, servings=s))


def store_image(img: Image.Image, max_side: int) -> str:
    img = img.copy()
    img.thumbnail((max_side, max_side))
    name = f"{uuid.uuid4().hex}.jpg"
    img.save(config.UPLOAD_DIR / name, "JPEG", quality=88 if max_side > 1600 else 85)
    return name


def upload_path(name: str):
    if not name or "/" in name or ".." in name:
        return None
    p = config.UPLOAD_DIR / name
    return p if p.is_file() else None


async def apply_image(r: Recipe, form) -> None:
    """Photo field of the recipe form. With the photo editor (v1.16) the form also sends `image_edit`: the crop and
    rotation to apply to the photo as pasted or chosen (or, without a new photo, to the original kept from last
    time). The original is kept in image_original so the edit can be changed later; see photos.py."""
    upload = form.get("image")
    data = b""
    if upload is not None and getattr(upload, "filename", ""):
        data = await upload.read()
    if form.get("remove_image"):
        for name in {r.image, r.image_original}:
            delete_image(name)
        r.image, r.image_original, r.image_edit = "", "", ""
    edit = photos.parse(form.get("image_edit"))
    if data:
        try:
            img = Image.open(io.BytesIO(data))
            img = ImageOps.exif_transpose(img).convert("RGB")
        except Exception:
            raise HTTPException(400, "That file doesn't look like an image.")
        old = {r.image, r.image_original}
        if edit is None:
            r.image, r.image_original, r.image_edit = store_image(img, 1600), "", ""
        else:
            r.image_original = store_image(img, photos.MAX_ORIGINAL)
            r.image = store_image(photos.apply(img, edit), photos.MAX_FINAL)
            r.image_edit = json.dumps(edit)
        for name in old:
            delete_image(name)
        return
    if not r.image and form.get("image_existing"):
        name = str(form.get("image_existing"))
        if upload_path(name):
            r.image = name
    if edit is not None and r.image:
        src = r.image_original if upload_path(r.image_original) else r.image
        path = upload_path(src)
        if not path:
            return
        try:
            final = store_image(photos.apply(photos.load(path), edit), photos.MAX_FINAL)
        except Exception:
            raise HTTPException(400, "That photo couldn't be edited.")
        if r.image != src:
            delete_image(r.image)
        r.image, r.image_original, r.image_edit = final, src, json.dumps(edit)


@app.post("/recipes/new")
async def recipe_create(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = Recipe(created_by_id=user.id)
        apply_form(db, r, form)
        await apply_image(r, form)
        db.add(r)
        db.flush()
        back = link_new_dish(db, r, form)
        db.commit()
        flash(request, f"Saved “{r.title}”." + (" Added to the meal." if back and form.get("after", "add") != "keep" and form.get("for_meal") else ""))
        return go(back or f"/recipes/{r.id}")


def link_new_dish(db, r: Recipe, form) -> str:
    """After saving a recipe written for a meal or from a "Serve with" idea: link it where it belongs.
    Returns the page to go back to (the meal), or ''."""
    pairing = my_pairing(db, to_int(form.get("pairing_id")))
    if pairing:
        pairing.side_id, pairing.title = r.id, r.title
    pair_for = db.get(Recipe, to_int(form.get("pair_for"))) if form.get("pair_for") else None
    if pair_for and not pairing and pair_for.id != r.id:
        db.add(Pairing(recipe_id=pair_for.id, side_id=r.id, role=str(form.get("role") or "Side")))
    meal = db.get(Recipe, to_int(form.get("for_meal"))) if form.get("for_meal") else None
    if not meal or meal.kind != "meal":
        return f"/recipes/{pair_for.id}" if pair_for else ""
    role = str(form.get("role", "Side"))
    role = role if role in ROLES else "Side"
    after = str(form.get("after", "add"))
    if after.startswith("replace:"):
        part = db.get(MealPart, to_int(after.split(":", 1)[1]))
        if part and part.meal_id == meal.id:
            # the replaced dish stays around as an alternative
            if not any(p.side_id == part.recipe_id for p in meal.pairings):
                db.add(Pairing(recipe_id=meal.id, side_id=part.recipe_id, role=part.role))
            part.recipe_id, part.servings = r.id, None
    elif after == "add":
        meal.parts.append(MealPart(recipe_id=r.id, role=role, position=len(meal.parts)))
    elif not pairing:  # keep: remember it as an alternative for this meal
        db.add(Pairing(recipe_id=meal.id, side_id=r.id, role=role))
    if form.get("pair_main"):
        for p in meal.parts:
            if p.role == "Main" and p.recipe_id != r.id and not any(x.side_id == r.id for x in p.recipe.pairings):
                db.add(Pairing(recipe_id=p.recipe_id, side_id=r.id, role=role))
    return f"/recipes/{meal.id}"


bread_result = meals.bread_result


@app.get("/recipes/{rid}", response_class=HTMLResponse)
def recipe_view(request: Request, rid: int, servings: int | None = None, piece_weight: float | None = None,
                total: float | None = None):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        if r.kind == "meal":
            return meal_view(request, db, user, r, servings)
        factor = 1.0
        res = None
        if r.kind == "bread":
            res = bread_result(r, servings, piece_weight, total)
            lines = ing.lines(bread.ingredients_text(res))
            servings = res.pieces
        else:
            if servings and r.servings:
                factor = servings / r.servings
            lines = [ing.scale_line(l, factor) for l in ing.lines(r.ingredients)]
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        review = kitchen.review_data(latest_review(db, r), r)
        table = guest_table(request, db, r, lines)
        return render(request, "recipe.html", {
            "r": r, "lines": lines, "servings": servings or r.servings, "factor": factor, "res": res,
            "piece_weight": piece_weight, "total": total,
            "cookbooks": cookbooks, "logs": r.logs[:10], "times_cooked": len(r.logs),
            "meals": MEALS, "ideas": meals.serve_with(r), "dishes": dish_choices(db, r.id),
            "in_meals": in_meals(db, r), "ai_ready": bool(ai_settings(db)[0]),
            "review": review, "notes_at": kitchen.notes_at(review),
            "marks": kitchen.marks(review, r, scaled=factor != 1),
            "twists": recipe_twists(db, r), "version_count": version_count(db, r),
            "share_url": share_url(request, r), "table": table,
            "people": guests.known_names(db)}, user=user)


def guest_table(request: Request, db, r: Recipe, lines: list[str]) -> dict | None:
    """Who this recipe is being cooked for: ?for=Anna,Tom, else the next time it is planned with guests.
    Returns the people, their notes per ingredient line, and the plan entry it came from."""
    want = request.query_params.get("for")
    plan = None
    if want is None:
        plan = db.scalars(select(MealPlan).where(MealPlan.recipe_id == r.id, MealPlan.day >= date.today(),
                                                 MealPlan.cooked.is_(False), MealPlan.guests != "")
                          .order_by(MealPlan.day, MealPlan.id).limit(1)).first()
        want = plan.guests if plan else ""
    names = guests.split_names(want)
    if not names:
        return None
    people = guests.profiles(db, names)
    notes = [n for n in guests.check(r, people, lines) if n.warns]
    by_line: dict[int, list] = {}
    for n in notes:
        if n.index >= 0:
            by_line.setdefault(n.index, []).append(n)
    return {"names": names, "who": ", ".join(names), "plan": plan, "people": people, "by_line": by_line,
            "whole": [n for n in notes if n.index < 0], "summary": guests.summary(notes),
            "steer": "Make it suit these guests: " + "; ".join(
                f"{n.guest} {n.text}" for n in guests.summary(notes) if n.kind != "like")[:290]}


def in_meals(db, r: Recipe) -> list[Recipe]:
    return list(db.scalars(select(Recipe).join(MealPart, MealPart.meal_id == Recipe.id)
                           .where(MealPart.recipe_id == r.id).distinct().order_by(Recipe.title)))


def meal_view(request: Request, db, user, r: Recipe, servings: int | None):
    serve_at = request.query_params.get("serve") or r.serve_at
    plan, missing = meals.game_plan(r, serve_at)
    total, hands_on = meals.meal_minutes(r)
    cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
    return render(request, "meal.html", {
        "r": r, "chapters": meals.chapters(r, servings), "servings": servings or r.servings,
        "plan": plan, "missing": missing, "serve_at": serve_at if meals.parse_time(serve_at) else "",
        "total": total, "hands_on": hands_on, "ideas": meals.serve_with(r), "dishes": dish_choices(db, r.id),
        "ai_ready": bool(ai_settings(db)[0]), "cookbooks": cookbooks, "logs": r.logs[:10],
        "times_cooked": len(r.logs), "meals": MEALS, "share_url": share_url(request, r)}, user=user)


@app.get("/recipes/{rid}/edit", response_class=HTMLResponse)
def recipe_edit(request: Request, rid: int):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        return render(request, "recipe_form.html", {
            "recipe": r, "draft": None, "cookbooks": cookbooks,
            "selected_cookbooks": {c.id for c in r.cookbooks},
            "kind": r.kind, "bread_spec": bread.load(r.bread), "dishes": dish_choices(db, r.id)}, user=user)


@app.post("/recipes/{rid}/edit")
async def recipe_update(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        with recipe_change(db, r, "Edited", "edit", user):
            apply_form(db, r, form)
            await apply_image(r, form)
        db.commit()
        flash(request, "Changes saved.")
        return go(f"/recipes/{r.id}")


@app.post("/recipes/{rid}/delete")
async def recipe_delete(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        delete_image(r.image)
        delete_image(r.image_original)
        title = r.title
        for l in r.logs:  # keep the name in the cooking calendar
            l.title = l.title or title
        db.delete(r)
        db.commit()
    flash(request, f"Deleted “{title}”.")
    return go("/recipes")


@app.post("/recipes/{rid}/favorite")
async def recipe_favorite(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        r.favorite = not r.favorite
        db.commit()
        return go(f"/recipes/{rid}")


@app.post("/recipes/{rid}/cookbooks")
async def recipe_cookbooks(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        ids = [to_int(x) for x in form.getlist("cookbooks")]
        r.cookbooks = list(db.scalars(select(Cookbook).where(Cookbook.id.in_([i for i in ids if i])))) if ids else []
        db.commit()
        flash(request, "Cookbooks updated.")
        return go(f"/recipes/{rid}")


@app.post("/recipes/{rid}/shopping")
async def recipe_to_shopping(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        servings = to_int(form.get("servings"))
        if r.kind == "meal":
            picked_m = set(form.getlist("item"))
            n = 0
            for c in meals.chapters(r, servings):
                for i, line in enumerate(c.lines):
                    if (form.get("all") or f"{c.part.id}:{i}" in picked_m) and not ing.is_header(line):
                        add_to_shopping(db, line, 1.0, f"{r.title} · {c.r.title}")
                        n += 1
            db.commit()
            flash(request, f"Added {n} item{'s' if n != 1 else ''} to the shopping list.")
            return go(f"/recipes/{rid}" + (f"?servings={servings}" if servings else ""))
        picked = {to_int(x) for x in form.getlist("item")}
        factor = servings / r.servings if servings and r.servings else 1.0
        all_lines = ing.lines(r.ingredients)
        if r.kind == "bread":  # amounts already resized by the bread calculator
            res = bread_result(r, servings, _float(form.get("piece_weight")), _float(form.get("total")))
            all_lines, factor = ing.lines(bread.ingredients_text(res)), 1.0
        n = 0
        for i, line in enumerate(all_lines):
            if i in picked and not ing.is_header(line):
                add_to_shopping(db, line, factor, r.title)
                n += 1
        db.commit()
    flash(request, f"Added {n} item{'s' if n != 1 else ''} to the shopping list.")
    return go(f"/recipes/{rid}" + (f"?servings={servings}" if servings else ""))


@app.post("/recipes/{rid}/cooked")
async def recipe_cooked(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        db.add(CookLog(recipe_id=r.id, cooked_on=to_date(form.get("cooked_on"), date.today()),
                       guests=str(form.get("guests", "")).strip(), notes=str(form.get("notes", "")).strip(),
                       rating=to_int(form.get("rating")), user_id=user.id))
        db.commit()
    flash(request, "Added to your cooking calendar.")
    return go(f"/recipes/{rid}")


@app.post("/recipes/{rid}/plan")
async def recipe_plan(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        day = to_date(form.get("day"), date.today())
        meal = str(form.get("meal", "dinner"))
        e = MealPlan(day=day, meal=meal if meal in MEALS else "dinner", recipe_id=r.id,
                     servings=to_int(form.get("servings")),
                     guests=guests.join_names(guests.split_names(str(form.get("guests", "")))))
        db.add(e)
        db.commit()
        flash(request, f"Planned for {day.strftime('%a %d %b')}.")
        warn_flash(request, db, e)
    return go(f"/planner?week={week_start(day).isoformat()}")


# ---------------------------------------------------------------- sharing a recipe with someone else

def share_url(request: Request, r: Recipe) -> str:
    return f"{oauth.base_url(request)}/s/{r.share_token}" if r.share_token else ""


@app.post("/recipes/{rid}/share")
async def recipe_share(request: Request, rid: int):
    """Turn the recipe's share link on (keeps an existing one) or off (old links stop working)."""
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        if form.get("action") == "stop":
            r.share_token = None
            flash(request, "Sharing stopped. The old link doesn't work any more; copies people saved stay theirs.")
        elif not r.share_token:
            r.share_token = secrets.token_urlsafe(16)
            flash(request, "Share link created. Anyone who has an account here and gets the link can read the "
                           "recipe and save a copy in their own cookbook.")
        db.commit()
    return go(f"/recipes/{rid}#share")


def shared_recipe(token: str):
    """The recipe behind a share link, read from its owner's cookbook (read-only session), or 404."""
    src = SessionLocal(info={"all_owners": True})
    r = src.scalar(select(Recipe).where(Recipe.share_token == token)) if token and len(token) <= 40 else None
    if not r:
        src.close()
        raise HTTPException(404, "This share link doesn't work any more. Ask for a new one.")
    return src, r


@app.get("/s/{token}", response_class=HTMLResponse)
def shared_view(request: Request, token: str):
    with db_session() as db:
        user = current_user(request, db)
        src, r = shared_recipe(token)
        with src:
            owner = src.get(User, r.owner_id)
            mine = r.owner_id == user.id
            copies = [] if mine else list(db.scalars(select(Recipe).where(Recipe.shared_from_id == r.id)
                                                     .order_by(Recipe.id)))
            res, chapters = None, []
            if r.kind == "meal":
                chapters = meals.chapters(r)
                lines, steps = [], []
            elif r.kind == "bread":
                res = bread_result(r)
                lines, steps = ing.lines(bread.ingredients_text(res)), r.steps
            else:
                lines, steps = ing.lines(r.ingredients), r.steps
            return render(request, "shared.html", {
                "r": r, "owner": owner.name if owner else "someone", "mine": mine, "copies": copies,
                "lines": lines, "steps": steps, "res": res, "chapters": chapters, "token": token}, user=user)


def copy_recipe(db, src: Recipe, user: User, owner_name: str, done: dict[int, Recipe]) -> Recipe:
    """A copy of someone's recipe in this person's cookbook. A meal brings copies of its dishes along."""
    if src.id in done:
        return done[src.id]
    c = Recipe(title=src.title, description=src.description, servings=src.servings, prep_minutes=src.prep_minutes,
               cook_minutes=src.cook_minutes, ingredients=src.ingredients, instructions=src.instructions,
               notes=src.notes, tags=src.tags, source_url=src.source_url, image=copy_image(src.image),
               kind=src.kind, bread=src.bread, serve_at=src.serve_at, created_by_id=user.id,
               shared_by=owner_name[:120], shared_from_id=src.id)
    db.add(c)
    db.flush()
    done[src.id] = c
    for p in src.parts:
        if p.recipe and p.recipe.kind != "meal":
            dish = copy_recipe(db, p.recipe, user, owner_name, done)
            c.parts.append(MealPart(recipe_id=dish.id, role=p.role, position=p.position, servings=p.servings))
    return c


@app.post("/s/{token}/save")
async def shared_save(request: Request, token: str):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        src, r = shared_recipe(token)
        with src:
            if r.owner_id == user.id:
                return go(f"/recipes/{r.id}")
            owner = src.get(User, r.owner_id)
            c = copy_recipe(db, r, user, owner.name if owner else "", {})
            db.commit()
    flash(request, f"Saved “{c.title}” in your cookbook. It's your own copy now: change it as you like.")
    return go(f"/recipes/{c.id}")


# ---------------------------------------------------------------- meals: "Serve with" ideas

def my_pairing(db, pid) -> Pairing | None:
    """A "Serve with" idea on one of this person's recipes (the recipe lookup is scoped to them)."""
    p = db.get(Pairing, pid) if pid else None
    return p if p and db.get(Recipe, p.recipe_id) else None


def pairing_or_404(db, pid: int) -> Pairing:
    p = my_pairing(db, pid)
    if not p:
        raise HTTPException(404, "That idea doesn't exist any more.")
    return p


@app.post("/recipes/{rid}/pairings/add")
async def pairing_add(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        side = db.get(Recipe, to_int(form.get("side_id"))) if form.get("side_id") else None
        role = str(form.get("role", "Side"))
        if side and side.id != r.id and not any(p.side_id == side.id for p in r.pairings):
            db.add(Pairing(recipe_id=r.id, side_id=side.id, role=role if role in ROLES else "Side"))
            db.commit()
    return go(f"/recipes/{rid}#serve-with")


@app.post("/pairings/{pid}/delete")
async def pairing_delete(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        p = pairing_or_404(db, pid)
        back = to_int(form.get("back")) or p.recipe_id
        db.delete(p)
        db.commit()
    return go(f"/recipes/{back}#serve-with")


@app.post("/pairings/{pid}/use")
async def pairing_use(request: Request, pid: int):
    """Put a "Serve with" dish into a meal: add it, or swap it for one of the meal's parts."""
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        p = pairing_or_404(db, pid)
        meal = recipe_or_404(db, to_int(form.get("meal_id"), 0))
        if meal.kind != "meal" or not p.side_id:
            raise HTTPException(400, "Only a recipe can be added to a meal.")
        swap = db.get(MealPart, to_int(form.get("part_id"))) if form.get("part_id") else None
        if swap and swap.meal_id == meal.id:
            old = swap.recipe_id
            swap.recipe_id, swap.servings = p.side_id, None
            if p.recipe_id == meal.id:   # the idea and the replaced dish trade places
                p.side_id, p.title = old, ""
            else:
                db.add(Pairing(recipe_id=meal.id, side_id=old, role=swap.role))
            msg = "Swapped."
        else:
            meal.parts.append(MealPart(recipe_id=p.side_id, role=p.role if p.role in ROLES else "Side",
                                       position=len(meal.parts)))
            msg = f"Added “{p.label}” to the meal."
        db.commit()
    flash(request, msg)
    return go(f"/recipes/{meal.id}")


@app.post("/recipes/{rid}/pairings/suggest")
async def pairing_suggest(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        key, model = ai_settings(db)
        existing = [p.label for p in meals.serve_with(r)] + [p.recipe.title for p in r.parts if p.recipe]
        try:
            ideas = await run_in_threadpool(ai.suggest_pairings, key, model, meals.ai_context(r), existing)
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}#serve-with")
        for i in ideas:
            db.add(Pairing(recipe_id=r.id, title=i["title"], note=i["note"],
                           role=i["role"] if i["role"] in ROLES else "Side", source="ai"))
        db.commit()
    flash(request, f"{len(ideas)} new idea{'s' if len(ideas) != 1 else ''} from the AI.")
    return go(f"/recipes/{rid}#serve-with")


@app.post("/pairings/{pid}/draft")
async def pairing_draft(request: Request, pid: int):
    """Turn a "Serve with" idea into a recipe: the AI drafts it, you check and save it."""
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        p = pairing_or_404(db, pid)
        ctx_recipe = (db.get(Recipe, to_int(form.get("meal_id"))) if to_int(form.get("meal_id")) else None) or p.recipe
        key, model = ai_settings(db)
        cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        note = ""
        draft = importer.RecipeDraft(title=p.title, description=p.note)
        if key:
            try:
                draft = await run_in_threadpool(ai.draft_recipe, key, model, p.title, p.note,
                                                meals.ai_context(ctx_recipe), ctx_recipe.servings)
                note = f"Drafted by AI from the idea “{p.title}”. Check it, change anything, then save."
            except ai.AIError as e:
                note = f"The AI could not draft it ({e}). Write it yourself below."
        else:
            note = "Add an Anthropic API key under Settings to have the AI draft this. For now, write it yourself."
        return render(request, "recipe_form.html", {
            "recipe": None, "draft": draft, "cookbooks": cookbooks, "selected_cookbooks": set(),
            "kind": "standard", "bread_spec": bread.default_spec(), "import_note": note,
            "dishes": dish_choices(db), **meal_context(db, ctx_recipe.id, p.id)}, user=user)


# ---------------------------------------------------------------- Kitchen review, twists, history

def latest_review(db, r: Recipe) -> RecipeReview | None:
    return db.scalar(select(RecipeReview).where(RecipeReview.recipe_id == r.id).order_by(RecipeReview.id.desc()))


def recipe_twists(db, r: Recipe) -> list[Twist]:
    """Twists to show: saved ones always, unsaved ideas only if made for the current lines."""
    ts = db.scalars(select(Twist).where(Twist.recipe_id == r.id).order_by(Twist.id)).all()
    b = kitchen.basis(r) if r.kind != "meal" else ""
    return [t for t in ts if t.variation_id or t.basis == b]


def version_count(db, r: Recipe) -> int:
    """Number of versions in History (the first version + one per change)."""
    return 1 + (db.scalar(select(func.count(RecipeVersion.id)).where(RecipeVersion.recipe_id == r.id)) or 0)


def suggestible(r: Recipe) -> None:
    if r.kind == "meal":
        raise HTTPException(400, "Review and twists work on single recipes. Open one of the meal's dishes.")


def make_variation(db, r: Recipe, user, title: str, description: str, ingredients: list[str], steps: list[str],
                   minutes_delta: int = 0, note: str = "") -> Recipe:
    v = Recipe(title=title[:300] or r.title, description=description, servings=r.servings,
               prep_minutes=r.prep_minutes, cook_minutes=r.cook_minutes, notes=r.notes, tags=r.tags,
               kind=r.kind, bread=r.bread, created_by_id=user.id, variation_of_id=r.id)
    if minutes_delta:
        if v.cook_minutes is not None or v.prep_minutes is None:
            v.cook_minutes = max(0, (v.cook_minutes or 0) + minutes_delta)
        else:
            v.prep_minutes = max(0, v.prep_minutes + minutes_delta)
    if note:
        v.notes = (v.notes + "\n\n" if v.notes else "") + note
    kitchen.set_lines(v, ingredients, steps)
    if r.kind == "bread":
        v.ingredients = r.ingredients
    v.cookbooks = list(r.cookbooks)
    db.add(v)
    db.flush()
    return v


@app.post("/recipes/{rid}/review")
async def review_start(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        suggestible(r)
        key, model = ai_settings(db)
        try:
            data = await run_in_threadpool(ai.review_recipe, key, model, kitchen.ai_text(r))
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}")
        for old in db.scalars(select(RecipeReview).where(RecipeReview.recipe_id == r.id)):
            db.delete(old)
        db.add(RecipeReview(recipe_id=r.id, data=json.dumps(kitchen.store_review(r, data), ensure_ascii=False),
                            basis=kitchen.basis(r)))
        db.commit()
    return go(f"/recipes/{rid}#review")


@app.post("/recipes/{rid}/review/clear")
async def review_clear(request: Request, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        for old in db.scalars(select(RecipeReview).where(RecipeReview.recipe_id == r.id)):
            db.delete(old)
        db.commit()
    return go(f"/recipes/{rid}")


def review_selection(request: Request, db, r: Recipe, ids) -> tuple[dict, list[int]]:
    review = kitchen.review_data(latest_review(db, r), r)
    if not review:
        flash(request, "There is no current review for this recipe. Ask for a new one.", "error")
        raise Redirect(f"/recipes/{r.id}")
    wanted = {to_int(i) for i in ids}
    chosen = [n["id"] for n in review["notes"] if n["id"] in wanted]
    return review, chosen


@app.get("/recipes/{rid}/review/preview", response_class=HTMLResponse)
def review_preview(request: Request, rid: int):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        review, chosen = review_selection(request, db, r, request.query_params.getlist("note"))
        if not chosen:
            flash(request, "Include at least one note to preview.", "error")
            return go(f"/recipes/{rid}#review")
        edits = kitchen.selected_edits(review, chosen)
        left, right, _, _ = kitchen.compare(r, edits)
        notes = [n for n in review["notes"] if n["id"] in chosen]
        return render(request, "compare.html", {
            "r": r, "left": left, "right": right, "mode": "review", "chosen": chosen, "notes": notes,
            "kicker": f"✦ Kitchen review · {len(chosen)} change{'s' if len(chosen) != 1 else ''}",
            "heading": r.title, "left_label": "Your recipe", "right_label": "✦ Improved",
            "back": f"/recipes/{r.id}#review", "back_label": "Back to the notes"}, user=user)


@app.post("/recipes/{rid}/review/apply")
async def review_apply(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        review, chosen = review_selection(request, db, r, form.getlist("note"))
        if not chosen:
            return go(f"/recipes/{rid}#review")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.selected_edits(review, chosen))
        titles = "; ".join(n["title"] for n in review["notes"] if n["id"] in chosen)
        if form.get("mode") == "copy":
            v = make_variation(db, r, user, f"{r.title} (improved)", r.description, new_ings, new_steps,
                               note=f"Kitchen review changes: {titles}")
            db.commit()
            flash(request, f"Saved as “{v.title}”. Your original is unchanged.")
            return go(f"/recipes/{v.id}")
        db.add(kitchen.snapshot(r, f"Kitchen review: {titles}", "review", user))
        kitchen.set_lines(r, new_ings, new_steps)
        drop_stale_suggestions(db, r)
        db.commit()
    flash(request, "Recipe updated. The old version is under History, if you want it back.")
    return go(f"/recipes/{rid}")


@app.post("/recipes/{rid}/twists")
async def twists_suggest(request: Request, rid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = recipe_or_404(db, rid)
        suggestible(r)
        key, model = ai_settings(db)
        steer = str(form.get("steer", "")).strip()[:300]
        existing = [t.title for t in recipe_twists(db, r)] + [v.title for v in r.variations]
        try:
            raw = await run_in_threadpool(ai.suggest_twists, key, model, kitchen.ai_text(r), existing, steer)
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go(f"/recipes/{rid}#twists")
        b, added = kitchen.basis(r), 0
        for t in raw:
            edits = kitchen.clean_edits(t.get("edits"), r)
            title = str(t.get("title", "")).strip()
            if not edits or not title:
                continue
            try:
                delta = int(t.get("minutes_delta") or 0)
            except (TypeError, ValueError):
                delta = 0
            db.add(Twist(recipe_id=r.id, title=title[:300], angle=str(t.get("angle", "")).strip()[:120],
                         summary=str(t.get("summary", "")).strip()[:600], minutes_delta=max(-600, min(600, delta)),
                         edits=json.dumps(edits, ensure_ascii=False), basis=b))
            added += 1
        db.commit()
    if not added:
        flash(request, "The AI had no usable twist this time. Try again or steer it.", "error")
    return go(f"/recipes/{rid}#twists")


def twist_or_404(db, tid: int) -> Twist:
    t = db.get(Twist, tid)
    if not t or not db.get(Recipe, t.recipe_id):
        raise HTTPException(404, "That twist doesn't exist any more.")
    return t


@app.get("/twists/{tid}", response_class=HTMLResponse)
def twist_preview(request: Request, tid: int):
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        if t.variation_id:
            return go(f"/recipes/{t.variation_id}")
        r = t.recipe
        if not kitchen.twist_valid(t):
            flash(request, "The recipe changed since this twist was suggested. Ask for new twists.", "error")
            return go(f"/recipes/{r.id}#twists")
        left, right, _, _ = kitchen.compare(r, kitchen.twist_edits(t))
        kick = "✦ Twist" + (f" · {t.angle}" if t.angle else "")
        if t.minutes_delta:
            kick += f" · {'+' if t.minutes_delta > 0 else '−'}{abs(t.minutes_delta)} min"
        return render(request, "compare.html", {
            "r": r, "t": t, "left": left, "right": right, "mode": "twist", "kicker": kick, "heading": t.title,
            "summary": t.summary, "left_label": f"{r.title} · your recipe", "right_label": "✦ With the twist",
            "back": f"/recipes/{r.id}#twists", "back_label": "Back to the twists"}, user=user)


@app.post("/twists/{tid}/save")
async def twist_save(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        if t.variation_id:
            return go(f"/recipes/{t.variation_id}")
        r = t.recipe
        if not kitchen.twist_valid(t):
            raise HTTPException(409, "The recipe changed since this twist was suggested.")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.twist_edits(t))
        v = make_variation(db, r, user, t.title, t.summary or r.description, new_ings, new_steps,
                           t.minutes_delta, note=f"A twist on “{r.title}”: {t.summary}".strip())
        t.variation_id = v.id
        db.commit()
        flash(request, f"Saved “{v.title}” as a variation of “{r.title}”.")
        return go(f"/recipes/{v.id}")


@app.post("/twists/{tid}/apply")
async def twist_apply(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        t = twist_or_404(db, tid)
        r = t.recipe
        if t.variation_id or not kitchen.twist_valid(t):
            raise HTTPException(409, "This twist can't be applied any more.")
        _, _, new_ings, new_steps = kitchen.compare(r, kitchen.twist_edits(t))
        db.add(kitchen.snapshot(r, f"Twist: {t.title}", "twist", user))
        kitchen.set_lines(r, new_ings, new_steps)
        if t.minutes_delta:
            if r.cook_minutes is not None or r.prep_minutes is None:
                r.cook_minutes = max(0, (r.cook_minutes or 0) + t.minutes_delta)
            else:
                r.prep_minutes = max(0, r.prep_minutes + t.minutes_delta)
        db.delete(t)
        drop_stale_suggestions(db, r)
        db.commit()
        rid = r.id
    flash(request, "Twist applied. The old version is under History, if you want it back.")
    return go(f"/recipes/{rid}")


@app.post("/twists/{tid}/delete")
async def twist_delete(request: Request, tid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        t = twist_or_404(db, tid)
        rid = t.recipe_id
        db.delete(t)
        db.commit()
    return go(f"/recipes/{rid}#twists")


# ---------------------------------------------------------------- history

CMP_MODES = ("since", "change", "clean")


@app.get("/recipes/{rid}/history", response_class=HTMLResponse)
def recipe_history(request: Request, rid: int, v: int | None = None, show: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        if r.kind == "meal":
            raise HTTPException(400, "Meals don't keep a history. Open one of the meal's dishes.")
        vs = history.versions(db, r)
        n = len(vs)
        sel = vs[min(max(v, 1), n) - 1] if v else (vs[-2] if n > 1 else vs[-1])
        if show not in CMP_MODES:
            show = "change" if sel.current else "since"
        if show == "change" and sel.number == 1:
            show = "clean"
        if show == "since" and sel.current:
            show = "clean"
        if show == "since":
            view = history.tracked(r, sel.content, vs[-1].content)
        elif show == "change":
            view = history.tracked(r, vs[sel.number - 2].content, sel.content)
        else:
            view = history.tracked(r, sel.content, None)
        later = vs[sel.number - 1:]          # this version and the ones after it
        changed_by = list(dict.fromkeys(x.badge[0] for x in vs if x.source in ("review", "twist", "claude")
                                         or (x.source == "edit" and x.who)))
        copy_title = f"{sel.content['title'] or r.title} (version {sel.number})"
        return render(request, "history.html", {
            "r": r, "versions": list(reversed(vs)), "sel": sel, "view": view, "show": show, "count": n,
            "later": later, "copy_title": copy_title, "changed_by": changed_by}, user=user)


@app.post("/recipes/{rid}/history/{num}")
async def history_use(request: Request, rid: int, num: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        vs = history.versions(db, r)
        if not 1 <= num <= len(vs):
            raise HTTPException(404, "That version doesn't exist.")
        ver = vs[num - 1]
        if form.get("action") == "copy":
            c = ver.content
            new = Recipe(title=(form.get("title") or "").strip()[:300] or f"{c['title'] or r.title} (version {num})",
                         tags=r.tags, source_url=r.source_url, kind=r.kind, created_by_id=user.id,
                         variation_of_id=r.id, image=copy_image(r.image),
                         **{f: val for f, val in c.items() if f != "title"})
            new.cookbooks = list(r.cookbooks)
            db.add(new)
            db.commit()
            flash(request, f"Created “{new.title}” from version {num}. “{r.title}” is unchanged.")
            return go(f"/recipes/{new.id}")
        if ver.current:
            flash(request, "That is already the current version.")
            return go(f"/recipes/{rid}/history")
        history.roll_back(db, r, ver, user)
        db.commit()
    flash(request, f"Rolled back to version {num}. The version you replaced is kept in History, so you can undo this.")
    return go(f"/recipes/{rid}")


# ---------------------------------------------------------------- import

@app.get("/import", response_class=HTMLResponse)
def import_page(request: Request, tab: str = "photo"):
    with db_session() as db:
        user = current_user(request, db)
        key, model = ai_settings(db)
        return render(request, "import.html", {"tab": tab, "ai_ready": bool(key), "model": model}, user=user)


def draft_form(request, db, user, draft: importer.RecipeDraft, image_name: str = "", note: str = ""):
    cookbooks = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
    return render(request, "recipe_form.html", {
        "recipe": None, "draft": draft, "image_existing": image_name, "cookbooks": cookbooks,
        "kind": "standard", "bread_spec": bread.default_spec(),
        "selected_cookbooks": set(), "import_note": note}, user=user)


@app.post("/import/url")
async def import_url(request: Request):
    form = await read_form(request)
    url = str(form.get("url", "")).strip()
    use_ai = bool(form.get("use_ai"))
    with db_session() as db:
        user = current_user(request, db)
        key, model = ai_settings(db)
        try:
            draft, html = await run_in_threadpool(importer.import_url, url)
        except importer.ImportError_ as e:
            flash(request, str(e), "error")
            return go("/import?tab=url")
        note = "Imported from the page's recipe data. Check it and save."
        if (not draft or not draft.is_useful()) and use_ai and key:
            try:
                draft = await run_in_threadpool(ai.extract_from_text, key, model, importer.page_text(html), url)
                note = "This page had no structured recipe data, so the AI read the page text. Please check it carefully."
            except ai.AIError as e:
                flash(request, str(e), "error")
                return go("/import?tab=url")
        if not draft or not draft.is_useful():
            msg = "No recipe data found on that page."
            if key and not use_ai:
                msg += " Tick “Let AI read the page” and try again."
            elif not key:
                msg += " With an Anthropic API key (Settings) the AI can read pages like this."
            flash(request, msg, "error")
            return go("/import?tab=url")
        image_name = ""
        data = await run_in_threadpool(importer.download_image, draft.image_url)
        if data:
            try:
                image_name = save_image(data)
            except Exception:
                image_name = ""
        return draft_form(request, db, user, draft, image_name, note)


@app.post("/import/photo")
async def import_photo(request: Request):
    form = await read_form(request)
    files = [f for f in form.getlist("photos") if getattr(f, "filename", "")]
    hint = str(form.get("hint", "")).strip()
    with db_session() as db:
        user = current_user(request, db)
        key, model = ai_settings(db)
        if not files:
            flash(request, "Choose at least one photo.", "error")
            return go("/import?tab=photo")
        blobs = [await f.read() for f in files]
        blobs = [b for b in blobs if b]
        if sum(len(b) for b in blobs) > 60 * 1024 * 1024:
            flash(request, "Those photos are too large together (max 60 MB).", "error")
            return go("/import?tab=photo")
        try:
            draft = await run_in_threadpool(ai.extract_from_images, key, model, blobs, hint)
        except ai.AIError as e:
            flash(request, str(e), "error")
            return go("/import?tab=photo")
        image_name = ""
        if form.get("keep_photo"):
            try:
                image_name = save_image(blobs[0])
            except Exception:
                pass
        return draft_form(request, db, user, draft, image_name,
                          "The AI read your photo. Check quantities and steps, then save.")


# ---------------------------------------------------------------- cookbooks

@app.get("/cookbooks", response_class=HTMLResponse)
def cookbook_list(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        books = db.scalars(select(Cookbook).order_by(Cookbook.name)).all()
        return render(request, "cookbooks.html", {"books": books}, user=user)


@app.post("/cookbooks/new")
async def cookbook_create(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        name = str(form.get("name", "")).strip()
        if not name:
            flash(request, "Give the cookbook a name.", "error")
            return go("/cookbooks")
        b = Cookbook(name=name[:200], description=str(form.get("description", "")).strip(),
                     color=str(form.get("color") or "#c2410c")[:20])
        db.add(b)
        db.commit()
        return go(f"/cookbooks/{b.id}")


@app.get("/cookbooks/{bid}", response_class=HTMLResponse)
def cookbook_view(request: Request, bid: int):
    with db_session() as db:
        user = current_user(request, db)
        b = cookbook_or_404(db, bid)
        in_book = {r.id for r in b.recipes}
        others = [r for r in db.scalars(select(Recipe).order_by(Recipe.title)).all() if r.id not in in_book]
        return render(request, "cookbook.html", {"b": b, "others": others}, user=user)


@app.post("/cookbooks/{bid}/edit")
async def cookbook_update(request: Request, bid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        b.name = str(form.get("name", b.name)).strip()[:200] or b.name
        b.description = str(form.get("description", "")).strip()
        b.color = str(form.get("color") or b.color)[:20]
        db.commit()
    flash(request, "Cookbook updated.")
    return go(f"/cookbooks/{bid}")


@app.post("/cookbooks/{bid}/add")
async def cookbook_add(request: Request, bid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        ids = [to_int(x) for x in form.getlist("recipe")]
        for r in db.scalars(select(Recipe).where(Recipe.id.in_([i for i in ids if i]))):
            if r not in b.recipes:
                b.recipes.append(r)
        db.commit()
    return go(f"/cookbooks/{bid}")


@app.post("/cookbooks/{bid}/remove/{rid}")
async def cookbook_remove(request: Request, bid: int, rid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = cookbook_or_404(db, bid)
        b.recipes = [r for r in b.recipes if r.id != rid]
        db.commit()
    return go(f"/cookbooks/{bid}")


@app.post("/cookbooks/{bid}/delete")
async def cookbook_delete(request: Request, bid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        b = db.get(Cookbook, bid)
        if b:
            db.delete(b)
            db.commit()
    flash(request, "Cookbook deleted. Its recipes are still in your collection.")
    return go("/cookbooks")


# ---------------------------------------------------------------- cooking calendar

@app.get("/calendar", response_class=HTMLResponse)
def calendar_view(request: Request, month: str = "", guest: list[str] = Query(default=[]), view: str = "",
                  year: int | None = None):
    """Cooking calendar. `guest` may repeat (?guest=Anna&guest=Tom): days where all of them were served are
    filled dark, days where only some of them were are filled lighter."""
    with db_session() as db:
        user = current_user(request, db)
        people = guests.known_names(db)
        canon = {p.lower(): p for p in people}
        sel = [canon.get(n.lower(), n) for n in guests.selection(guest)]
        recipes = db.scalars(select(Recipe).order_by(Recipe.title)).all()
        ctx = {"people": people, "sel": sel, "recipes": recipes, "chips": _guest_chips(people, sel),
               "gq": _guest_query(sel), "short": guests.initials(sel), "all_label": guests.all_label(sel),
               "sel_text": guests.names_text(sel) if sel else "", "sel_or": guests.names_text(sel, "or") if sel else "", "guest": sel[0] if len(sel) == 1 else ""}
        if view == "year":
            all_logs = db.scalars(select(CookLog).order_by(CookLog.cooked_on, CookLog.id)).all()
            y = year or date.today().year
            ctx.update({"view": "year", "yv": guests.year_view(all_logs, sel, y), "first": date(y, 1, 1),
                        "profile": guests.get(db, sel[0]) if len(sel) == 1 else None})
            return render(request, "calendar.html", ctx, user=user)
        try:
            first = datetime.strptime(month, "%Y-%m").date() if month else date.today().replace(day=1)
        except ValueError:
            first = date.today().replace(day=1)
        days_in = cal.monthrange(first.year, first.month)[1]
        last = first.replace(day=days_in)
        month_logs = db.scalars(select(CookLog).where(CookLog.cooked_on >= first, CookLog.cooked_on <= last)
                                .order_by(CookLog.cooked_on, CookLog.id)).all()
        by_day: dict[date, list] = {}
        for l in month_logs:
            by_day.setdefault(l.cooked_on, []).append(l)
        states = guests.day_states(month_logs, sel) if sel else {}
        logs = [l for l in month_logs if not sel or guests.served_any(l.guests, sel)]
        weeks = cal.Calendar(firstweekday=0).monthdatescalendar(first.year, first.month)
        prev_m = (first - timedelta(days=1)).replace(day=1)
        next_m = last + timedelta(days=1)
        ctx.update({"view": "month", "first": first, "weeks": weeks, "by_day": by_day, "logs": logs, "states": states,
                    "n_all": sum(1 for x in states.values() if x.state == "all"),
                    "n_some": sum(1 for x in states.values() if x.state == "some"),
                    "prev_m": prev_m, "next_m": next_m})
        return render(request, "calendar.html", ctx, user=user)


def _guest_query(sel: list[str]) -> str:
    """'&guest=Anna&guest=Tom' for links that keep the selection."""
    return "".join("&guest=" + quote(n) for n in sel)


def _guest_chips(people: list[str], sel: list[str]) -> list[dict]:
    """One chip per person; its link toggles that person in or out of the selection."""
    low = {n.lower() for n in sel}
    out = []
    for p in people:
        on = p.lower() in low
        nxt = [n for n in sel if n.lower() != p.lower()] if on else sel + [p]
        out.append({"name": p, "on": on, "q": _guest_query(nxt)})
    return out


# ---------------------------------------------------------------- guest book

@app.get("/guests", response_class=HTMLResponse)
def guest_book(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        rows = []
        logs = db.scalars(select(CookLog).where(CookLog.guests != "").order_by(CookLog.cooked_on, CookLog.id)).all()
        for name in guests.known_names(db):
            mine = [l for l in logs if guests.has_name(l.guests, name)]
            rows.append({"name": name, "n": len(mine), "first": mine[0].cooked_on if mine else None,
                         "last": mine[-1] if mine else None, "guest": guests.get(db, name)})
        total = db.scalar(select(func.count(CookLog.id)))
        first = db.scalar(select(func.min(CookLog.cooked_on)))
        return render(request, "guests.html", {"rows": rows, "total": total, "since": first}, user=user)


@app.post("/guests/new")
async def guest_new(request: Request):
    form = await read_form(request)
    name = " ".join(str(form.get("name", "")).replace(",", " ").split())[:120]
    if not name:
        return go("/guests")
    with db_session() as db:
        current_user(request, db)
        guests.get_or_create(db, name)
        db.commit()
    return go(f"/guests/{quote(name)}")


@app.get("/guests/{name}", response_class=HTMLResponse)
def guest_page(request: Request, name: str, view: str = "", year: int | None = None):
    with db_session() as db:
        user = current_user(request, db)
        name = " ".join(unquote(name).split())
        gb = guests.book(db, name)
        if gb.guest:
            name = gb.guest.name
        elif gb.logs:
            name = next(n for n in guests.split_names(gb.logs[-1].guests) if n.lower() == name.lower())
        today = date.today()
        coming = []
        for e in guests.plans_for(db, name, today):
            coming.append((e, guests.warnings(e.recipe, [gb.guest]) if e.recipe and gb.guest else []))
        ctx = {"gb": gb, "name": name, "g": gb.guest, "coming": coming, "view": "year" if view == "year" else "meals",
               "favs": guests.favourites(gb.logs), "fresh": guests.never_served(db, gb.logs, gb.guest),
               "common_allergies": guests.COMMON_ALLERGIES, "common_intolerances": guests.COMMON_INTOLERANCES,
               "last": gb.logs[-1] if gb.logs else None}
        if ctx["view"] == "year":
            all_logs = db.scalars(select(CookLog).order_by(CookLog.cooked_on, CookLog.id)).all()
            y = year or (gb.logs[-1].cooked_on.year if gb.logs else today.year)
            ctx["yv"] = guests.year_view(all_logs, name, y)
        return render(request, "guest.html", ctx, user=user)


@app.post("/guests/{name}/traits")
async def guest_trait_add(request: Request, name: str):
    form = await read_form(request)
    name = " ".join(unquote(name).split())
    t = guests.parse_traits_form(form)
    with db_session() as db:
        current_user(request, db)
        if not t:
            flash(request, "Say what it is, e.g. “Eggs” or “Mushrooms”.", "error")
        else:
            g = guests.get_or_create(db, name)
            traits = [x for x in g.traits if not (x.get("kind") == t["kind"] and
                                                   x.get("label", "").lower() == t["label"].lower())]
            g.set_traits(traits + [t])
            db.commit()
    return go(f"/guests/{quote(name)}#table")


@app.post("/guests/{name}/traits/{i}/delete")
async def guest_trait_delete(request: Request, name: str, i: int):
    await read_form(request)
    name = " ".join(unquote(name).split())
    with db_session() as db:
        current_user(request, db)
        g = guests.get(db, name)
        if g and 0 <= i < len(g.traits):
            traits = g.traits
            traits.pop(i)
            g.set_traits(traits)
            db.commit()
    return go(f"/guests/{quote(name)}#table")


@app.post("/guests/{name}/notes")
async def guest_notes(request: Request, name: str):
    form = await read_form(request)
    name = " ".join(unquote(name).split())
    with db_session() as db:
        current_user(request, db)
        g = guests.get_or_create(db, name)
        g.notes = str(form.get("notes", "")).strip()[:2000]
        db.commit()
    return go(f"/guests/{quote(name)}#table")


@app.post("/calendar/new")
async def calendar_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        rid = my_recipe_id(db, to_int(form.get("recipe_id")))
        title = str(form.get("title", "")).strip()
        if not rid and not title:
            flash(request, "Pick a recipe or type what you cooked.", "error")
            return go("/calendar")
        d = to_date(form.get("cooked_on"), date.today())
        db.add(CookLog(recipe_id=rid, title=title, cooked_on=d, guests=str(form.get("guests", "")).strip(),
                       notes=str(form.get("notes", "")).strip(), rating=to_int(form.get("rating")),
                       user_id=user.id))
        db.commit()
    return go(f"/calendar?month={d.strftime('%Y-%m')}")


@app.post("/calendar/{lid}/delete")
async def calendar_delete(request: Request, lid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        l = db.get(CookLog, lid)
        m = l.cooked_on.strftime("%Y-%m") if l else ""
        if l:
            db.delete(l)
            db.commit()
    return go(f"/calendar?month={m}")


# ---------------------------------------------------------------- meal planner

@app.get("/planner", response_class=HTMLResponse)
def planner(request: Request, week: str = ""):
    with db_session() as db:
        user = current_user(request, db)
        ws = week_start(to_date(week, date.today()))
        days = [ws + timedelta(days=i) for i in range(7)]
        entries = db.scalars(select(MealPlan).where(MealPlan.day >= ws, MealPlan.day < ws + timedelta(days=7))
                             .order_by(MealPlan.id)).all()
        grid: dict[tuple, list] = {}
        for e in entries:
            grid.setdefault((e.day, e.meal), []).append(e)
        return render(request, "planner.html", {
            "days": days, "grid": grid, "meals": MEALS, "ws": ws, "warn": plan_warnings(db, entries),
            "prev_w": ws - timedelta(days=7), "next_w": ws + timedelta(days=7),
            "has_entries": bool(entries), "people": guests.known_names(db)}, user=user)


def plan_warnings(db, entries) -> dict[int, list]:
    """Planner entry id -> warnings for the people it is planned for."""
    out = {}
    for e in entries:
        names = guests.split_names(e.guests)
        if e.recipe and names:
            out[e.id] = guests.warnings(e.recipe, guests.profiles(db, names))
    return out


def pick_groups(db, people: list) -> dict[str, list]:
    """Every recipe sorted for this table: love / ok / swap / no, each with its notes."""
    groups: dict[str, list] = {"love": [], "ok": [], "swap": [], "no": []}
    for r in db.scalars(select(Recipe).order_by(Recipe.title)):
        notes = guests.summary(guests.check(r, people)) if people else []
        shown = [n for n in notes if n.warns or n.kind == "like"]
        groups[guests.verdict(notes)].append((r, shown))
    return groups


@app.get("/planner/pick", response_class=HTMLResponse)
def planner_pick(request: Request, day: str = "", meal: str = "dinner", who: str = "", add: str = "",
                 drop: str = "", q: str = "", recipe_id: int | None = None, partial: int = 0):
    """Add to the planner: say who is coming, then pick from recipes sorted by what suits them."""
    with db_session() as db:
        user = current_user(request, db)
        d = to_date(day, date.today())
        meal = meal if meal in MEALS else "dinner"
        names = [n for n in guests.split_names(who + "," + add) if n.lower() != drop.strip().lower()]
        people = guests.profiles(db, names)
        groups = pick_groups(db, people)
        if q.strip():
            ql = q.strip().lower()
            groups = {k: [x for x in v if ql in x[0].title.lower()] for k, v in groups.items()}
        picked, picked_notes, better = None, [], []
        rid = my_recipe_id(db, recipe_id)
        if rid:
            picked = db.get(Recipe, rid)
            picked_notes = guests.warnings(picked, people)
            better = (groups["love"] + groups["ok"])[:3]
        needs = [(n, g) for g in people for n in g.traits
                 if n.get("kind") in ("allergy", "intolerance") or (n.get("kind") == "dislike" and n.get("strong"))]
        loves = [(n, g) for g in people for n in g.traits if n.get("kind") == "like"]
        return render(request, "planner_pick.html", {
            "day": d, "meal": meal, "meals": MEALS, "names": names, "who": guests.join_names(names),
            "people": people, "known": [n for n in guests.known_names(db) if n.lower() not in
                                        {x.lower() for x in names}],
            "groups": groups, "q": q, "picked": picked, "picked_notes": picked_notes, "better": better,
            "needs": needs, "loves": loves, "partial": bool(partial),
            "back": f"/planner?week={week_start(d).isoformat()}"}, user=user)


@app.post("/planner/add")
async def planner_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        day = to_date(form.get("day"), date.today())
        rid = my_recipe_id(db, to_int(form.get("recipe_id")))
        note = str(form.get("note", "")).strip()
        meal = str(form.get("meal", "dinner"))
        who = guests.join_names(guests.split_names(str(form.get("guests", ""))))
        if rid or note:
            e = MealPlan(day=day, meal=meal if meal in MEALS else "dinner", recipe_id=rid, note=note,
                         servings=to_int(form.get("servings")), guests=who)
            db.add(e)
            db.commit()
            warn_flash(request, db, e)
    return go(f"/planner?week={week_start(day).isoformat()}")


def warn_flash(request: Request, db, e: MealPlan) -> None:
    if not (e.recipe and e.guests):
        return
    ws = [n for n in guests.warnings(e.recipe, guests.profiles(db, guests.split_names(e.guests)))
          if n.kind != "like"]
    if ws:
        flash(request, f"Heads-up for “{e.label}”: " + "; ".join(f"{n.guest} {n.text}" for n in ws) + ".", "error")


@app.post("/planner/{pid}/guests")
async def planner_guests(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        if not e:
            return go("/planner")
        e.guests = guests.join_names(guests.split_names(str(form.get("guests", ""))))
        db.commit()
        warn_flash(request, db, e)
        return go(f"/planner?week={week_start(e.day).isoformat()}")


@app.post("/planner/{pid}/delete")
async def planner_delete(request: Request, pid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        ws = week_start(e.day).isoformat() if e else ""
        if e:
            db.delete(e)
            db.commit()
    return go(f"/planner?week={ws}")


@app.post("/planner/{pid}/move")
async def planner_move(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        e = db.get(MealPlan, pid)
        if e:
            e.day = to_date(form.get("day"), e.day)
            meal = str(form.get("meal", e.meal))
            e.meal = meal if meal in MEALS else e.meal
            db.commit()
            return go(f"/planner?week={week_start(e.day).isoformat()}")
    return go("/planner")


@app.post("/planner/{pid}/cooked")
async def planner_cooked(request: Request, pid: int):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        e = db.get(MealPlan, pid)
        if not e:
            return go("/planner")
        e.cooked = True
        db.add(CookLog(recipe_id=e.recipe_id, title="" if e.recipe_id else e.note, cooked_on=e.day,
                       guests=str(form.get("guests", "")).strip() or e.guests, user_id=user.id))
        db.commit()
        flash(request, f"Logged “{e.label}” in your cooking calendar.")
        return go(f"/planner?week={week_start(e.day).isoformat()}")


@app.post("/planner/shopping")
async def planner_shopping(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        ws = week_start(to_date(form.get("week"), date.today()))
        entries = db.scalars(select(MealPlan).where(MealPlan.day >= ws, MealPlan.day < ws + timedelta(days=7),
                                                    MealPlan.recipe_id.is_not(None),
                                                    MealPlan.leftovers.is_(False))).all()
        n = sum(add_recipe_to_shopping(db, e.recipe, e.servings) for e in entries)
        db.commit()
    flash(request, f"Added ingredients from {len(entries)} planned meal{'s' if len(entries) != 1 else ''} "
                   f"to the shopping list ({n} lines, duplicates merged).")
    return go("/shopping")


# ---------------------------------------------------------------- AI meal plan ("Plan the next 5 days")

def ai_plan_page(request: Request, db, user, st: dict):
    country = autoplan.country_of(db, user.id)
    days = autoplan.views(db, st, country)
    return render(request, "planner_ai.html", {
        "st": st, "days": days, "budgets": autoplan.BUDGETS, "weights": autoplan.WEIGHTS,
        "countries": autoplan.COUNTRIES, "country": country, "people": guests.known_names(db),
        "table": autoplan.table(db, st), "flow": autoplan.flow(st), "meals": MEALS,
        "can_apply": any(d.recipe and not d.planned and d.budget != "skip" for d in days),
        "min_start": date.today().isoformat()}, user=user)


@app.get("/planner/ai", response_class=HTMLResponse)
def planner_ai(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        return ai_plan_page(request, db, user, autoplan.load(db, user.id, date.today()))


@app.post("/planner/ai")
async def planner_ai_post(request: Request):
    form = await read_form(request)
    do = str(form.get("do") or "save")
    with db_session() as db:
        user = current_user(request, db)
        today = date.today()
        country = str(form.get("country", ""))
        if "country" in form and country in autoplan.COUNTRIES:
            set_setting(db, user_key(autoplan.COUNTRY_KEY, user.id), country)
        country = autoplan.country_of(db, user.id)
        if do == "reset":
            st = autoplan.new_state(today + timedelta(days=1), country,
                                    autoplan.load(db, user.id, today).get("home") or 2)
            autoplan.save(db, user.id, st)
            db.commit()
            return go("/planner/ai")
        st = autoplan.read_form(form, autoplan.load(db, user.id, today), country, today)
        if do == "apply":
            added = autoplan.apply(db, st, country)
            autoplan.save(db, user.id, autoplan.new_state(today + timedelta(days=1), country, st["home"], st["meal"]))
            db.commit()
            flash(request, f"Added {len(added)} meal{'s' if len(added) != 1 else ''} to the planner"
                           + (f", {added[0].day.strftime('%a %d %b')} to {added[-1].day.strftime('%a %d %b')}."
                              if added else "."))
            first = date.fromisoformat(st["start"])
            return go(f"/planner?week={week_start(first).isoformat()}")
        if do == "plan" or do.startswith("swap:"):
            key, model = ai_settings(db)
            only, avoid = None, {}
            if do.startswith("swap:"):
                i = to_int(do[5:], -1)
                if 0 <= i < autoplan.DAYS:
                    only = {i}
                    if st["days"][i].get("recipe_id"):
                        avoid[i] = st["days"][i]["recipe_id"]
                    st["days"][i]["locked"] = False
            try:
                st = await run_in_threadpool(autoplan.plan, db, st, country, key, model, only, avoid)
            except ai.AIError as e:
                flash(request, str(e), "error")
        autoplan.save(db, user.id, st)
        db.commit()
    return go("/planner/ai")


# ---------------------------------------------------------------- shopping list

@app.get("/shopping", response_class=HTMLResponse)
def shopping(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        items = db.scalars(select(ShoppingItem).order_by(ShoppingItem.checked, ShoppingItem.position)).all()
        return render(request, "shopping.html", {"items": items}, user=user)


@app.post("/shopping/add")
async def shopping_add(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        for line in ing.lines(str(form.get("text", ""))):
            add_to_shopping(db, line)
        db.commit()
    return go("/shopping")


@app.post("/shopping/{iid}/toggle")
async def shopping_toggle(request: Request, iid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        it = db.get(ShoppingItem, iid)
        if it:
            it.checked = not it.checked
            db.commit()
        if request.headers.get("x-requested-with") == "fetch":
            return JSONResponse({"checked": bool(it and it.checked)})
    return go("/shopping")


@app.post("/shopping/{iid}/delete")
async def shopping_delete(request: Request, iid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        it = db.get(ShoppingItem, iid)
        if it:
            db.delete(it)
            db.commit()
    return go("/shopping")


@app.post("/shopping/clear")
async def shopping_clear(request: Request):
    form = await read_form(request)
    with db_session() as db:
        current_user(request, db)
        stmt = select(ShoppingItem)
        if form.get("what") != "all":
            stmt = stmt.where(ShoppingItem.checked.is_(True))
        for it in db.scalars(stmt):
            db.delete(it)
        db.commit()
    return go("/shopping")


@app.get("/shopping.txt")
def shopping_text(request: Request):
    with db_session() as db:
        current_user(request, db)
        items = db.scalars(select(ShoppingItem).where(ShoppingItem.checked.is_(False))
                           .order_by(ShoppingItem.position)).all()
        text = "\n".join(f"- {' '.join(x for x in [ing.display_amount(i.quantity, i.unit), i.name] if x)}" for i in items)
        return Response(text + "\n", media_type="text/plain; charset=utf-8")


# ---------------------------------------------------------------- settings

@app.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request):
    with db_session() as db:
        user = current_user(request, db)
        return render(request, "settings.html", settings_context(request, db, user), user=user)


def settings_context(request: Request, db, user: User) -> dict:
    key, model = ai_settings(db)
    backups = backup.list_backups() if user.is_admin else []
    everyone = db.scalars(select(User).order_by(User.username)).all() if user.is_admin else []
    users = [u for u in everyone if u.status == "active"]
    waiting = sorted((u for u in everyone if u.status == "pending"), key=lambda u: u.created_at or datetime.min)
    declined = [u for u in everyone if u.status == "declined"]
    return {
        "waiting": waiting, "declined": declined, "signup": google.signup_settings(db),
        "active_count": len(users),
        "has_key": bool(key), "key_from_env": bool(config.ANTHROPIC_API_KEY),
        "key_hint": (key[:7] + "…" + key[-4:]) if len(key) > 12 else "",
        "model": model, "model_from_env": bool(config.AI_MODEL), "default_model": config.DEFAULT_AI_MODEL,
        "users": users, "kiosk_token": get_setting(db, user_key("kiosk_token", user.id)),
        "base_url": str(request.base_url).rstrip("/"),
        "mcp_enabled": config.MCP_ENABLED, "mcp_url": oauth.resource_url(request),
        "connections": connections(db, user), "staples": ", ".join(pantry.staples(db)),
        "backups": backups, "nightly": backup.nightly_settings(db), "backup_dir": str(config.BACKUP_DIR),
        "recipe_counts": dict(db.execute(select(Recipe.owner_id, func.count(Recipe.id)).group_by(Recipe.owner_id)
                                         .execution_options(all_owners=True)).all()) if user.is_admin else {}}


def connections(db, user: User) -> list[dict]:
    """The Claude connector access of this person: one row per connected app (OAuth grant) or personal token."""
    rows: dict[str, dict] = {}
    for t in db.scalars(select(ApiToken).where(ApiToken.user_id == user.id).order_by(ApiToken.id)):
        row = rows.setdefault(t.grant, {"grant": t.grant, "kind": "personal" if t.kind == "personal" else "app",
                                        "name": t.name, "hint": t.hint if t.kind == "personal" else "",
                                        "write": oauth.SCOPE_WRITE in t.scope.split(),
                                        "created": t.created_at, "last_used": None})
        if t.last_used_at and (not row["last_used"] or t.last_used_at > row["last_used"]):
            row["last_used"] = t.last_used_at
        if t.created_at and row["created"] and t.created_at < row["created"]:
            row["created"] = t.created_at
    return list(rows.values())


@app.post("/settings/tokens/new")
async def settings_token_new(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        name = str(form.get("name", "")).strip()[:200] or "Personal token"
        scope = oauth.SCOPE_READ + (" " + oauth.SCOPE_WRITE if form.get("write") else "")
        raw = oauth.new_token(db, user.id, "personal", "p_" + secrets.token_urlsafe(12), scope, name=name)
        db.commit()
        # Shown once on this page and never stored in readable form, so it is not put in the session cookie.
        ctx = settings_context(request, db, user)
        ctx["new_token"] = raw
        return render(request, "settings.html", ctx, user=user)


@app.post("/settings/tokens/{grant}/revoke")
async def settings_token_revoke(request: Request, grant: str):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        n = 0
        for t in db.scalars(select(ApiToken).where(ApiToken.grant == grant, ApiToken.user_id == user.id)):
            db.delete(t)
            n += 1
        db.commit()
    flash(request, "Disconnected." if n else "That access was already removed.")
    return go("/settings#claude")


@app.post("/settings/ai")
async def settings_ai(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        if not user.is_admin:
            raise HTTPException(403, "Only an admin can change AI settings.")
        if form.get("clear_key"):
            set_setting(db, "anthropic_api_key", "")
        elif str(form.get("api_key", "")).strip():
            set_setting(db, "anthropic_api_key", str(form.get("api_key")).strip())
        set_setting(db, "ai_model", str(form.get("model", "")).strip())
        db.commit()
    flash(request, "AI settings saved.")
    return go("/settings")


@app.post("/settings/password")
async def settings_password(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        if user.password_hash and not verify_password(str(form.get("current", "")), user.password_hash):
            flash(request, "Your current password is not correct.", "error")
        elif len(str(form.get("new", ""))) < 8:
            flash(request, "The new password needs at least 8 characters.", "error")
        else:
            user.password_hash = hash_password(str(form.get("new")))
            db.commit()
            flash(request, "Password changed.")
    return go("/settings")


@app.post("/settings/users/new")
async def settings_user_new(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        if not user.is_admin:
            raise HTTPException(403)
        username = str(form.get("username", "")).strip().lower()
        pw = str(form.get("password", ""))
        if not username or len(pw) < 8:
            flash(request, "Username and a password with at least 8 characters are required.", "error")
        elif db.scalar(select(User).where(User.username == username)):
            flash(request, "That username is taken.", "error")
        else:
            db.add(User(username=username, display_name=str(form.get("display_name", "")).strip(),
                        password_hash=hash_password(pw), is_admin=bool(form.get("is_admin"))))
            db.commit()
            flash(request, f"Added {username}.")
    return go("/settings")


@app.post("/settings/users/{uid}/delete")
async def settings_user_delete(request: Request, uid: int):
    await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        if not user.is_admin or uid == user.id:
            raise HTTPException(403)
        u = db.get(User, uid)
        if u:
            images = [n for row in db.execute(select(Recipe.image, Recipe.image_original)
                                              .where(Recipe.owner_id == uid).execution_options(all_owners=True))
                      for n in row if n]
            for key in ("pantry_staples", "kiosk_token"):
                s = db.get(Setting, user_key(key, uid))
                if s:
                    db.delete(s)
            name = u.name
            db.delete(u)  # the database removes their cookbook with them (owner_id ON DELETE CASCADE)
            db.commit()
            for img in images:
                delete_image(img)
            flash(request, f"Removed {name} and their cookbook.")
    return go("/settings")


@app.get("/export.json")
def export_json(request: Request):
    """Download all recipes, cookbooks and the cooking log as JSON (backup / migration)."""
    with db_session() as db:
        current_user(request, db)
        recipes = db.scalars(select(Recipe).order_by(Recipe.id)).all()
        out = {
            "exported_at": datetime.now().isoformat(timespec="seconds"),
            "recipes": [{
                "id": r.id, "title": r.title, "description": r.description, "servings": r.servings,
                "prep_minutes": r.prep_minutes, "cook_minutes": r.cook_minutes,
                "ingredients": ing.lines(r.ingredients), "instructions": r.steps, "notes": r.notes,
                "tags": r.tag_list, "source_url": r.source_url, "image": r.image, "rating": r.rating,
                "favorite": r.favorite, "cookbooks": [c.name for c in r.cookbooks],
                "kind": r.kind, "bread": bread.load(r.bread) if r.kind == "bread" else None,
                "serve_at": r.serve_at, "variation_of": r.variation_of_id,
                "parts": [{"recipe_id": p.recipe_id, "role": p.role, "servings": p.servings} for p in r.parts],
                "serve_with": [{"recipe_id": p.side_id, "title": p.label, "note": p.note, "role": p.role,
                                "source": p.source} for p in r.pairings],
            } for r in recipes],
            "cookbooks": [{"name": b.name, "description": b.description, "color": b.color}
                          for b in db.scalars(select(Cookbook))],
            "cook_log": [{"date": l.cooked_on.isoformat(), "recipe_id": l.recipe_id, "title": l.label,
                          "guests": l.guests, "notes": l.notes, "rating": l.rating}
                         for l in db.scalars(select(CookLog).order_by(CookLog.cooked_on))],
            "guests": [{"name": g.name, "profile": g.traits, "notes": g.notes}
                       for g in db.scalars(select(Guest).order_by(Guest.name))],
        }
        return Response(json.dumps(out, ensure_ascii=False, indent=2), media_type="application/json",
                        headers={"Content-Disposition": "attachment; filename=cookbook-export.json"})


# ---------------------------------------------------------------- backup and restore (admin, app/backup.py)

def admin_user(request: Request, db) -> User:
    user = current_user(request, db)
    if not user.is_admin:
        raise HTTPException(403, "Only an admin can make or restore backups.")
    return user


@app.post("/settings/backups/new")
async def backup_new(request: Request):
    await read_form(request)
    with db_session() as db:
        user = admin_user(request, db)
    path = await run_in_threadpool(backup.create, "manual", user.username)
    flash(request, f"Backup made: {backup.info(path).summary}.")
    return go("/settings#backups")


@app.post("/settings/backups/nightly")
async def backup_nightly(request: Request):
    form = await read_form(request)
    with db_session() as db:
        admin_user(request, db)
        backup.save_nightly_settings(db, bool(form.get("enabled")), to_int(form.get("hour"), backup.DEFAULT_HOUR),
                                     to_int(form.get("keep"), backup.DEFAULT_KEEP))
        db.commit()
    flash(request, "Nightly backup settings saved.")
    return go("/settings#backups")


@app.get("/settings/backups/{name}/download")
def backup_download(request: Request, name: str):
    with db_session() as db:
        admin_user(request, db)
    try:
        path = backup.path_of(name)
    except backup.BackupError:
        raise HTTPException(404) from None
    return FileResponse(path, media_type="application/zip", filename=name)


@app.post("/settings/backups/{name}/delete")
async def backup_delete(request: Request, name: str):
    await read_form(request)
    with db_session() as db:
        admin_user(request, db)
    try:
        backup.delete(name)
        flash(request, "Backup deleted.")
    except backup.BackupError as e:
        flash(request, str(e), "error")
    return go("/settings#backups")


@app.post("/settings/backups/upload")
async def backup_upload(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = admin_user(request, db)
    f = form.get("file")
    if not getattr(f, "filename", ""):
        flash(request, "Choose a backup file first.", "error")
        return go("/settings#backups")
    try:
        path = await run_in_threadpool(backup.store_upload, f.file, user.username)
    except backup.BackupError as e:
        flash(request, str(e), "error")
        return go("/settings#backups")
    return go(f"/settings/backups/{path.name}/restore")


@app.get("/settings/backups/{name}/restore", response_class=HTMLResponse)
def backup_restore_page(request: Request, name: str):
    with db_session() as db:
        user = admin_user(request, db)
        try:
            item = backup.info(backup.path_of(name))
        except backup.BackupError:
            raise HTTPException(404) from None
        now = backup.current_counts()
        rows = [(many, item.tables.get(table), now["tables"].get(table)) for table, _one, many in backup.SUMMARY]
        rows.append(("photos", item.photos, now["photos"]))
        return render(request, "restore.html", {"item": item, "rows": rows}, user=user)


@app.post("/settings/backups/{name}/restore")
async def backup_restore(request: Request, name: str):
    form = await read_form(request)
    with db_session() as db:
        user = admin_user(request, db)
    if str(form.get("confirm", "")).strip().lower() != "restore":
        flash(request, "Type RESTORE to confirm. Nothing was changed.", "error")
        return go(f"/settings/backups/{name}/restore")
    try:
        result = await run_in_threadpool(backup.restore, backup.path_of(name), user.username)
    except backup.BackupError as e:
        flash(request, str(e), "error")
        return go(f"/settings/backups/{name}/restore")
    # The people in the backup may not be the people signed in now, so everyone signs in again.
    request.session.clear()
    flash(request, "The backup was restored. Sign in again. The state from before is kept as the backup "
                   f"“{result['safety']}”, in case you want it back.")
    return go("/login")


@app.exception_handler(OwnershipError)
async def _ownership_error(request: Request, exc: OwnershipError):
    log.warning("Refused a change across cookbooks on %s: %s", request.url.path, exc)
    return render(request, "error.html", {"code": 404, "message": "That page doesn't exist."}, status=404)


@app.exception_handler(StarletteHTTPException)
async def _http_error(request: Request, exc: StarletteHTTPException):
    msgs = {404: "That page doesn't exist.", 403: "You don't have permission to do that."}
    msg = exc.detail if isinstance(exc.detail, str) and exc.detail not in ("Not Found", "Forbidden") \
        else msgs.get(exc.status_code, "Something went wrong.")
    return render(request, "error.html", {"code": exc.status_code, "message": msg}, status=exc.status_code)



# ---------------------------------------------------------------- display modes, cook mode, kitchen display

@app.get("/display/{mode}")
def set_display(request: Request, mode: str, next: str = "/"):
    if mode not in DISPLAY_MODES:
        raise HTTPException(404)
    if not next.startswith("/") or next.startswith("//"):
        next = "/"
    resp = go(next)
    resp.set_cookie("cookbook_display", mode, max_age=60 * 60 * 24 * 365 * 5, samesite="lax",
                    secure=config.SECURE_COOKIES)
    return resp


@app.get("/recipes/{rid}/cook", response_class=HTMLResponse)
def cook_mode(request: Request, rid: int, step: int = 0, servings: int | None = None,
              piece_weight: float | None = None, total: float | None = None, view: str = ""):
    """Step-by-step view: step 0 = ingredients, 1..n = method steps. Works without JavaScript (paged links),
    which is what e-paper readers need; tablets get swipe/arrow keys and a screen wake lock via app.js."""
    with db_session() as db:
        user = current_user(request, db)
        r = recipe_or_404(db, rid)
        factor = servings / r.servings if servings and r.servings else 1.0
        res = None
        all_steps = meals.meal_steps(r) if r.kind == "meal" else r.steps
        if r.kind == "meal":
            lines = meals.meal_lines(r, servings)
        elif r.kind == "bread":
            res = bread_result(r, servings, piece_weight, total)
            lines = ing.lines(bread.ingredients_text(res))
        else:
            lines = [ing.scale_line(l, factor) for l in ing.lines(r.ingredients)]
        steps = [s for s in all_steps if not ing.is_header(s)]
        step = max(0, min(step, len(steps)))
        # Section header that applies to the current step, if any.
        section = ""
        n = 0
        for s in all_steps:
            if ing.is_header(s):
                section = ing.header_text(s)
            else:
                n += 1
                if n == step:
                    break
        # E-paper shows the whole recipe on one page by default (columns follow the screen size);
        # view=steps gives the one-step-per-screen mode, view=page the whole recipe in any mode.
        mode = display_mode(request)
        if view not in ("page", "steps"):
            view = "page" if mode == "epaper" else "steps"
        q = f"&servings={servings}" if servings else ""
        if res and piece_weight:
            q += f"&piece_weight={piece_weight:g}"
        if res and total:
            q += f"&total={total:g}"
        qb = q  # size only; the view links add their own view
        if mode == "epaper":
            q += "&view=steps"
        return render(request, "cook.html", {
            "r": r, "lines": lines, "steps": steps, "step": step, "total": len(steps),
            "section": section if step else "", "servings": servings or r.servings, "q": q, "res": res,
            "hide_nav": True, "view": view, "all_steps": all_steps, "qb": qb}, user=user)


def kiosk_owner(request: Request, db, token: str) -> int | None:
    """Whose kitchen display to show: the owner of a valid display link, else the signed-in person."""
    if token:
        for s in db.scalars(select(Setting).where(Setting.key.like("kiosk_token:%"))):
            if s.value and secrets.compare_digest(s.value, token):
                return to_int(s.key.split(":", 1)[1])
    uid = request.session.get("uid")
    return uid if uid and db.get(User, uid) else None


@app.get("/kitchen", response_class=HTMLResponse)
def kitchen_display(request: Request, token: str = "", refresh: int = 900, days: int = 3):
    """Read-only overview for a wall tablet or e-paper screen: today's and the next days' meals and the
    shopping list. Opens with a secret display link (no login needed) or when signed in."""
    with db_session() as db:
        owner = kiosk_owner(request, db, token)
        if not owner:
            if not token:
                current_user(request, db)  # redirects to login
            raise HTTPException(403, "This display link is not valid any more. Create a new one in Settings.")
        bind_owner(db, owner)
        today = date.today()
        mode = request.query_params.get("display") or display_mode(request)
        if "days" not in request.query_params and mode == "epaper":
            days = 7  # e-paper: CSS shows as many days as the screen has room for
        days = max(1, min(days, 7))
        plan = db.scalars(select(MealPlan).where(MealPlan.day >= today, MealPlan.day < today + timedelta(days=days))
                          .order_by(MealPlan.day)).all()
        by_day = {today + timedelta(days=i): [] for i in range(days)}
        for e in sorted(plan, key=lambda p: MEALS.index(p.meal) if p.meal in MEALS else 9):
            by_day[e.day].append(e)
        items = db.scalars(select(ShoppingItem).where(ShoppingItem.checked.is_(False))
                           .order_by(ShoppingItem.position)).all()
        last = db.scalars(select(CookLog).order_by(CookLog.cooked_on.desc(), CookLog.id.desc())
                          .limit(6 if mode == "epaper" else 3)).all()
        # "Cooking today": the next uncooked recipe planned for today (dinner first), shown in full on
        # displays with room for it.
        todays = [e for e in by_day.get(today, []) if e.recipe and not e.cooked]
        todays.sort(key=lambda e: 0 if e.meal == "dinner" else 1)
        feature, feature_lines, feature_steps = None, [], []
        if todays:
            e = todays[0]
            feature = e
            feature_steps = meals.meal_steps(e.recipe) if e.recipe.kind == "meal" else e.recipe.steps
            if e.recipe.kind == "meal":
                feature_lines = meals.meal_lines(e.recipe, e.servings)
            elif e.recipe.kind == "bread":
                feature_lines = ing.lines(bread.ingredients_text(bread_result(e.recipe, e.servings)))
            else:
                f = e.servings / e.recipe.servings if e.servings and e.recipe.servings else 1.0
                feature_lines = [ing.scale_line(l, f) for l in ing.lines(e.recipe.ingredients)]
        return render(request, "kitchen.html", {
            "feature": feature, "feature_lines": feature_lines, "feature_steps": feature_steps,
            "by_day": by_day, "items": items, "last": last, "now": datetime.now(),
            "refresh": max(60, refresh) if refresh else 0, "token": token, "mode": mode,
            "signed_in": bool(request.session.get("uid"))})


@app.post("/settings/kiosk")
async def settings_kiosk(request: Request):
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        key = user_key("kiosk_token", user.id)
        if form.get("action") == "revoke":
            set_setting(db, key, "")
            flash(request, "Display link turned off.")
        else:
            set_setting(db, key, secrets.token_urlsafe(24))
            flash(request, "New display link created. Old links stop working.")
        db.commit()
    return go("/settings#display")



@app.get("/levain", response_class=HTMLResponse)
def levain_calculator(request: Request, target: float = 45, s: float = 1, w: float = 3, f: float = 5,
                      h: float = 100):
    """Stand-alone sourdough levain build calculator (target weight + feed ratio + starter hydration)."""
    with db_session() as db:
        user = current_user(request, db)
        b = bread.levain_build(target, s, w, f, h)
        return render(request, "levain.html", {"b": b, "target": target, "s": s, "w": w, "f": f, "h": h},
                      user=user)


# ---------------------------------------------------------------- Claude connector (MCP + OAuth)

from . import mcp_server  # noqa: E402

app.include_router(oauth.router)
app.include_router(google.router)
app.include_router(mcp_server.router)

# Machine endpoints for MCP clients may be called from other origins (e.g. a browser-based MCP client).
# They use bearer tokens, never the session cookie, so allowing any origin does not expose the web app.
CORS_PATHS = ("/mcp", "/oauth/token", "/oauth/register", "/oauth/revoke", "/token", "/register")
CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "Authorization, Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, "
                                    "Last-Event-ID",
    "Access-Control-Expose-Headers": "WWW-Authenticate, Mcp-Session-Id",
    "Access-Control-Max-Age": "86400",
}


@app.middleware("http")
async def _mcp_cors(request: Request, call_next):
    path = request.url.path
    if path not in CORS_PATHS and not path.startswith("/.well-known/"):
        return await call_next(request)
    if request.method == "OPTIONS":
        return Response(status_code=204, headers=CORS_HEADERS)
    response = await call_next(request)
    response.headers.update(CORS_HEADERS)
    return response
