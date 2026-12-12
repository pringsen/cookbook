from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from .. import history
from ..db import Recipe
from ..web import copy_image, current_user, db_session, flash, go, read_form, recipe_or_404, render

router = APIRouter()


CMP_MODES = ("since", "change", "clean")


@router.get("/recipes/{rid}/history", response_class=HTMLResponse)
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


@router.post("/recipes/{rid}/history/{num}")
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
