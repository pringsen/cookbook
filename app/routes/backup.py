"""Backup and restore (admin, v1.17): Settings → Backup and restore. The work is done in app/backup.py."""
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse

from .. import backup
from ..db import User
from ..web import current_user, db_session, flash, go, read_form, render, to_int

router = APIRouter()


def admin_user(request: Request, db) -> User:
    user = current_user(request, db)
    if not user.is_admin:
        raise HTTPException(403, "Only an admin can make or restore backups.")
    return user


@router.post("/settings/backups/new")
async def backup_new(request: Request):
    await read_form(request)
    with db_session() as db:
        user = admin_user(request, db)
    path = await run_in_threadpool(backup.create, "manual", user.username)
    flash(request, f"Backup made: {backup.info(path).summary}.")
    return go("/settings#backups")


@router.post("/settings/backups/nightly")
async def backup_nightly(request: Request):
    form = await read_form(request)
    with db_session() as db:
        admin_user(request, db)
        backup.save_nightly_settings(db, bool(form.get("enabled")), to_int(form.get("hour"), backup.DEFAULT_HOUR),
                                     to_int(form.get("keep"), backup.DEFAULT_KEEP))
        db.commit()
    flash(request, "Nightly backup settings saved.")
    return go("/settings#backups")


@router.get("/settings/backups/{name}/download")
def backup_download(request: Request, name: str):
    with db_session() as db:
        admin_user(request, db)
    try:
        path = backup.path_of(name)
    except backup.BackupError:
        raise HTTPException(404) from None
    return FileResponse(path, media_type="application/zip", filename=name)


@router.post("/settings/backups/{name}/delete")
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


@router.post("/settings/backups/upload")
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


@router.get("/settings/backups/{name}/restore", response_class=HTMLResponse)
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


@router.post("/settings/backups/{name}/restore")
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
