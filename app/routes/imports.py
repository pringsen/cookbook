from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from .. import ai, bread, importer
from ..db import Cookbook
from ..web import ai_settings, current_user, db_session, flash, go, read_form, render, save_image

router = APIRouter()


@router.get("/import", response_class=HTMLResponse)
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


@router.post("/import/url")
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


@router.post("/import/photo")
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
