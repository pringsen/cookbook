import json
import secrets
from datetime import datetime

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from sqlalchemy import func, select

from .. import backup, bread, config, google, oauth, pantry
from .. import ingredients as ing
from ..auth import hash_password, verify_password
from ..db import ApiToken, Cookbook, CookLog, Guest, Recipe, Setting, User, get_setting, set_setting, user_key
from ..web import ai_settings, current_user, db_session, delete_image, flash, go, read_form, render

router = APIRouter()


@router.get("/settings", response_class=HTMLResponse)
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


@router.post("/settings/tokens/new")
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


@router.post("/settings/tokens/{grant}/revoke")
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


@router.post("/settings/ai")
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


@router.post("/settings/password")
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


@router.post("/settings/users/new")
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


@router.post("/settings/users/{uid}/delete")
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


@router.get("/export.json")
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
