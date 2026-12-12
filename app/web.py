"""Shared helpers for the web pages: templates, rendering, sign-in, forms, images and lookups used by
several routers in app/routes/."""
import io
import logging
import secrets
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates
from PIL import Image, ImageOps
from sqlalchemy import func, select

from . import bread, config, google, guests, kitchen, meals, oauth, pantry
from . import ingredients as ing
from .db import (
    ROLES,
    Cookbook,
    MealPlan,
    Pairing,
    Recipe,
    RecipeReview,
    RecipeVersion,
    SessionLocal,
    Twist,
    User,
    bind_owner,
    get_setting,
    owner_of,
)

log = logging.getLogger("cookbook")


BASE = Path(__file__).parent


MEALS = ["breakfast", "lunch", "dinner", "snack"]


templates = Jinja2Templates(directory=BASE / "templates")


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


bread_result = meals.bread_result


def share_url(request: Request, r: Recipe) -> str:
    return f"{oauth.base_url(request)}/s/{r.share_token}" if r.share_token else ""


def my_pairing(db, pid) -> Pairing | None:
    """A "Serve with" idea on one of this person's recipes (the recipe lookup is scoped to them)."""
    p = db.get(Pairing, pid) if pid else None
    return p if p and db.get(Recipe, p.recipe_id) else None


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


def warn_flash(request: Request, db, e: MealPlan) -> None:
    if not (e.recipe and e.guests):
        return
    ws = [n for n in guests.warnings(e.recipe, guests.profiles(db, guests.split_names(e.guests)))
          if n.kind != "like"]
    if ws:
        flash(request, f"Heads-up for “{e.label}”: " + "; ".join(f"{n.guest} {n.text}" for n in ws) + ".", "error")
