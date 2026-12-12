"""Bake log for bread recipes (v1.18): log a bake with its crumb photo, change or delete it, and take the best
bake's hydration into the recipe. The ledger itself is part of the recipe page (templates/_bake_log.html)."""
import json
from datetime import date

from fastapi import APIRouter, HTTPException, Request

from .. import bakelog, bread
from ..actions import recipe_change
from ..db import CookLog
from ..web import current_user, db_session, delete_image, flash, go, read_form, recipe_or_404, save_image, to_date, \
    to_int

router = APIRouter()


def bread_or_404(db, rid: int):
    r = recipe_or_404(db, rid)
    if r.kind != "bread":
        raise HTTPException(400, "Only bread recipes have a bake log.")
    return r


def bake_or_404(db, r, lid) -> CookLog:
    l = db.get(CookLog, lid)
    if not l or l.recipe_id != r.id:
        raise HTTPException(404, "Bake not found")
    return l


@router.post("/recipes/{rid}/bakes")
async def bake_save(request: Request, rid: int):
    form = await read_form(request)
    upload = form.get("photo")
    data = await upload.read() if upload is not None and getattr(upload, "filename", "") else b""
    with db_session() as db:
        user = current_user(request, db)
        r = bread_or_404(db, rid)
        lid = to_int(form.get("log_id"))
        l = bake_or_404(db, r, lid) if lid else CookLog(recipe_id=r.id, user_id=user.id)
        if data:
            try:
                name = save_image(data)
            except Exception:
                raise HTTPException(400, "That file doesn't look like an image.")
            delete_image(l.photo)
            l.photo = name
        elif form.get("remove_photo"):
            delete_image(l.photo)
            l.photo = ""
        kept = bakelog.load(l.bake).get("tip_kept")
        values = bakelog.from_form(form)
        if kept is not None and values.get("hydration") == kept:
            values["tip_kept"] = kept
        l.bake = json.dumps(values, ensure_ascii=False)
        l.cooked_on = to_date(form.get("cooked_on"), l.cooked_on or date.today())
        l.rating = to_int(form.get("rating"))
        l.notes = str(form.get("notes", "")).strip()
        if not lid:
            l.guests = ""
            db.add(l)
        db.commit()
    flash(request, "Bake saved." if lid else "Bake added to the log and your cooking calendar.")
    return go(f"/recipes/{rid}#bakelog")


@router.post("/recipes/{rid}/bakes/{lid}/delete")
async def bake_delete(request: Request, rid: int, lid: int):
    await read_form(request)
    with db_session() as db:
        current_user(request, db)
        r = bread_or_404(db, rid)
        l = bake_or_404(db, r, lid)
        delete_image(l.photo)
        db.delete(l)
        db.commit()
    flash(request, "Bake deleted.")
    return go(f"/recipes/{rid}#bakelog")


@router.post("/recipes/{rid}/bakes/{lid}/hydration")
async def bake_hydration(request: Request, rid: int, lid: int):
    """The tip's buttons: set the recipe to this bake's hydration, or keep the recipe as it is."""
    form = await read_form(request)
    with db_session() as db:
        user = current_user(request, db)
        r = bread_or_404(db, rid)
        l = bake_or_404(db, r, lid)
        values = bakelog.load(l.bake)
        target = values.get("hydration")
        if target is None:
            raise HTTPException(400, "That bake has no hydration.")
        shown = bakelog.fmt("hydration", target)
        if form.get("action") == "keep":
            values["tip_kept"] = target
            l.bake = json.dumps(values, ensure_ascii=False)
            db.commit()
            return go(f"/recipes/{rid}#bakelog")
        spec = bread.load(r.bread)
        current = round(bread.compute(spec).hydration, 1)
        with recipe_change(db, r, f"Hydration set to {shown} from the bake log", "edit", user):
            if not bakelog.set_hydration(spec, target, current):
                raise HTTPException(400, "This recipe has no water (liquid) row to change.")
            r.bread = bread.dump(spec)
            r.ingredients = bread.ingredients_text(bread.compute(spec))
        db.commit()
    flash(request, f"Recipe set to {shown} hydration. The old version is in History.")
    return go(f"/recipes/{rid}")
