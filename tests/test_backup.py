"""Backup and restore (v1.17). Run on an EMPTY database:
   DATA_DIR=$(mktemp -d) BACKUP_SCHEDULER=false PYTHONPATH=. python tests/test_backup.py
   (or with DATABASE_URL=postgresql+psycopg://… for Postgres)
# env: BACKUP_SCHEDULER=false
"""
import io
import json
import re
import zipfile
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app import auth, backup, config
from app.db import Base, CookLog, MealPlan, Recipe, RecipeVersion, SessionLocal, ShoppingItem, User, engine
from app.main import app


def csrf(c, url="/settings"):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(url).text).group(1)


def login(c, user):
    tok = re.search(r'name="csrf" value="([^"]+)"', c.get("/login").text).group(1)
    r = c.post("/login", data={"username": user, "password": "pass-pass", "csrf": tok}, follow_redirects=False)
    assert r.status_code == 303, r.text


def dump():
    """Every row of every table, to compare before and after."""
    out = {}
    with engine.connect() as conn:
        for t in Base.metadata.sorted_tables:
            order = list(t.primary_key.columns) or list(t.columns)
            out[t.name] = [dict(r._mapping) for r in conn.execute(t.select().order_by(*order))]
    return out


# ---------------------------------------------------------------- seed: two people, a variation that points "down"
with SessionLocal() as db:
    ph = User(username="philipp", display_name="Philipp", password_hash=auth.hash_password("pass-pass"), is_admin=True)
    an = User(username="anna", display_name="Anna", password_hash=auth.hash_password("pass-pass"))
    db.add_all([ph, an]); db.commit(); PH, AN = ph.id, an.id
(config.UPLOAD_DIR / "aaaa.jpg").write_bytes(b"\xff\xd8photo-one")
(config.UPLOAD_DIR / "bbbb.jpg").write_bytes(b"\xff\xd8photo-two")
with SessionLocal(info={"owner_id": PH}) as db:
    later = Recipe(title="Sourdough twist", ingredients="500 g flour", instructions="Bake.", image="bbbb.jpg")
    db.add(later); db.flush()
    base = Recipe(title="Sourdough", ingredients="500 g flour\n350 g water", instructions="Mix.\nBake.",
                  image="aaaa.jpg", favorite=True, rating=5, kind="standard")
    db.add(base); db.flush()
    later.variation_of_id = base.id   # the original has the higher id
    db.add(RecipeVersion(recipe_id=base.id, title="Sourdough v0", reason="edit", author_id=PH))
    db.add(CookLog(recipe_id=base.id, cooked_on=date(2026, 12, 1), guests="Anna, Oma", notes="good"))
    db.add(MealPlan(recipe_id=base.id, day=date.today() + timedelta(1), meal="dinner"))
    db.add(ShoppingItem(name="flour", quantity=1.5, unit="kg"))
    db.commit()
with SessionLocal(info={"owner_id": AN}) as db:
    db.add(Recipe(title="Anna's soup", ingredients="1 pumpkin", instructions="Cook."))
    db.commit()
BEFORE = dump()

with TestClient(app) as c:
    # ------------------------------------------------------------ only an admin
    login(c, "anna")
    s = c.get("/settings").text
    assert "Back up now" not in s and "Download export" in s
    assert c.post("/settings/backups/new", data={"csrf": csrf(c)}).status_code == 403
    c.post("/logout", data={"csrf": csrf(c)})

    login(c, "philipp")
    s = c.get("/settings").text
    assert "Back up now" in s and "No backups yet." in s and "Back up every night" in s

    # ------------------------------------------------------------ make a backup
    r = c.post("/settings/backups/new", data={"csrf": csrf(c)}, follow_redirects=True)
    assert "Backup made: 3 recipes, 2 people" in r.text and "2 photos" in r.text, r.text
    [b] = backup.list_backups()
    assert b.kind == "manual" and b.by == "philipp" and b.tables["recipes"] == 3 and b.photos == 2
    with zipfile.ZipFile(backup.backup_dir() / b.name) as z:
        names = set(z.namelist())
        assert {"manifest.json", "uploads/aaaa.jpg", "uploads/bbbb.jpg"} <= names
        assert {f"db/{t.name}.json" for t in Base.metadata.sorted_tables} <= names   # every table, also new ones
        assert z.read("uploads/aaaa.jpg") == b"\xff\xd8photo-one"
    r = c.get(f"/settings/backups/{b.name}/download")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    DOWNLOADED = r.content
    assert c.get("/settings/backups/..%2F.secret_key/download").status_code == 404
    assert c.get("/settings/backups/nope.zip/download").status_code == 404

    # ------------------------------------------------------------ change things, then restore
    with SessionLocal(info={"owner_id": PH}) as db:
        db.add(Recipe(title="Made after the backup", ingredients="x", instructions="y"))
        r0 = db.scalar(select(Recipe).where(Recipe.title == "Sourdough"))
        r0.title = "Renamed"
        db.query(ShoppingItem).delete()
        db.commit()
    (config.UPLOAD_DIR / "aaaa.jpg").unlink()
    (config.UPLOAD_DIR / "cccc.jpg").write_bytes(b"new photo")
    with SessionLocal() as db:
        db.query(User).filter(User.username == "anna").delete()   # removes her cookbook too
        db.commit()
    assert dump() != BEFORE

    page = c.get(f"/settings/backups/{b.name}/restore").text
    assert "Restore this backup?" in page and "Type <b>RESTORE</b> to confirm" in page
    assert re.search(r"<th>People</th><td>2</td><td>1</td>", page), page
    # no confirmation: nothing happens
    r = c.post(f"/settings/backups/{b.name}/restore", data={"csrf": csrf(c), "confirm": "yes"}, follow_redirects=True)
    assert "Type RESTORE to confirm" in r.text
    with SessionLocal() as db:
        assert db.scalar(select(func.count(User.id))) == 1

    r = c.post(f"/settings/backups/{b.name}/restore", data={"csrf": csrf(c), "confirm": "RESTORE"},
               follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert "The backup was restored" in c.get("/login").text
    AFTER = dump()
    for t in BEFORE:
        assert AFTER[t] == BEFORE[t], (t, BEFORE[t], AFTER[t])
    assert sorted(p.name for p in config.UPLOAD_DIR.iterdir()) == ["aaaa.jpg", "bbbb.jpg"]
    assert (config.UPLOAD_DIR / "aaaa.jpg").read_bytes() == b"\xff\xd8photo-one"
    with SessionLocal(info={"owner_id": PH}) as db:
        tw = db.scalar(select(Recipe).where(Recipe.title == "Sourdough twist"))
        assert tw.variation_of.title == "Sourdough"
        # new rows get fresh ids (Postgres sequences were moved past the restored ids)
        n = Recipe(title="New after restore", ingredients="a", instructions="b"); db.add(n); db.commit()
        assert n.id > max(r["id"] for r in BEFORE["recipes"])
        db.delete(n); db.commit()

    # the state before the restore was kept, and can itself be restored
    login(c, "philipp")
    kinds = sorted(i.kind for i in backup.list_backups())
    assert kinds == ["before-restore", "manual"], kinds
    safety = next(i for i in backup.list_backups() if i.kind == "before-restore")
    assert safety.tables["users"] == 1 and safety.photos == 2 and safety.tables["recipes"] == 3
    with zipfile.ZipFile(backup.backup_dir() / safety.name) as z:
        assert "uploads/cccc.jpg" in z.namelist()
    s = c.get("/settings").text
    assert "Before a restore" in s and "Made by hand" in s

    # ------------------------------------------------------------ upload a backup file
    tok = csrf(c)
    r = c.post("/settings/backups/upload", data={"csrf": tok},
               files={"file": ("cookbook.zip", DOWNLOADED, "application/zip")}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("-uploaded.zip/restore"), r.headers
    up = r.headers["location"].split("/")[3]
    assert "Restore this backup?" in c.get(r.headers["location"]).text
    # uploading the same file again keeps one copy
    r = c.post("/settings/backups/upload", data={"csrf": csrf(c)},
               files={"file": ("cookbook.zip", DOWNLOADED, "application/zip")}, follow_redirects=False)
    assert r.headers["location"].split("/")[3] == up
    assert sum(1 for i in backup.list_backups() if i.kind == "uploaded") == 1

    def upload(content, name="x.zip"):
        return c.post("/settings/backups/upload", data={"csrf": csrf(c)},
                      files={"file": (name, content, "application/zip")}, follow_redirects=True).text

    assert "not a .zip file" in upload(b"hello")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("readme.txt", "hi")
    assert "has no manifest.json" in upload(buf.getvalue())
    # a file outside the allowed folders is refused at restore time
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(DOWNLOADED)) as src, zipfile.ZipFile(buf, "w") as z:
        for n in src.namelist():
            z.writestr(n, src.read(n))
        z.writestr("uploads/../../evil.txt", "x")
    path = backup.store_upload(io.BytesIO(buf.getvalue()))
    try:
        backup.restore(path)
        raise AssertionError("restored a backup with a bad path")
    except backup.BackupError as e:
        assert "unexpected file" in str(e)
    assert not (config.DATA_DIR / "evil.txt").exists()
    path.unlink()
    # newer format than this app
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("manifest.json", json.dumps({"format": "cookbook-backup", "format_version": 99}))
    assert "newer version" in upload(buf.getvalue())
    assert not [p for p in backup.backup_dir().iterdir() if p.name.startswith(".tmp-")]

    # ------------------------------------------------------------ an older backup: missing columns and extra tables
    buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(DOWNLOADED)) as src, zipfile.ZipFile(buf, "w") as z:
        for n in src.namelist():
            data = src.read(n)
            if n == "db/recipes.json":
                rows = json.loads(data)
                for row in rows:
                    row.pop("image_original", None); row.pop("share_token", None)
                    row["column_from_the_future"] = 1
                data = json.dumps(rows)
            z.writestr(n, data)
        z.writestr("db/table_from_the_future.json", "[]")
    path = backup.store_upload(io.BytesIO(buf.getvalue()))
    res = backup.restore(path)
    assert res["skipped"] == ["table_from_the_future"]
    with SessionLocal(info={"owner_id": PH}) as db:
        assert db.scalar(select(func.count(Recipe.id))) == 2
        assert {r.image_original for r in db.scalars(select(Recipe))} == {""}

    # ------------------------------------------------------------ delete a backup
    login(c, "philipp")
    r = c.post(f"/settings/backups/{up}/delete", data={"csrf": csrf(c)}, follow_redirects=True)
    assert "Backup deleted." in r.text and up not in [i.name for i in backup.list_backups()]

    # ------------------------------------------------------------ nightly settings
    r = c.post("/settings/backups/nightly", data={"csrf": csrf(c), "hour": "4", "keep": "2"}, follow_redirects=True)
    assert "Nightly backup settings saved." in r.text
    with SessionLocal() as db:
        assert backup.nightly_settings(db) == {"enabled": False, "hour": 4, "keep": 2}
    c.post("/settings/backups/nightly", data={"csrf": csrf(c), "enabled": "1", "hour": "4", "keep": "2"})
    with SessionLocal() as db:
        assert backup.nightly_settings(db) == {"enabled": True, "hour": 4, "keep": 2}

S = {"enabled": True, "hour": 3, "keep": 2}
assert not backup.nightly_due(datetime(2026, 12, 12, 2, 59), S, [])
assert backup.nightly_due(datetime(2026, 12, 12, 3, 0), S, [])
assert not backup.nightly_due(datetime(2026, 12, 12, 9, 0), S, ["cookbook-backup-20261212-030001-nightly.zip"])
assert backup.nightly_due(datetime(2026, 12, 12, 9, 0), S, ["cookbook-backup-20261212-030001-manual.zip",
                                                            "cookbook-backup-20261211-030001-nightly.zip"])
assert not backup.nightly_due(datetime(2026, 12, 12, 9, 0), dict(S, enabled=False), [])

# three nights: only the last two nightly backups are kept, the others stay
for day in (10, 11, 12):
    p = backup.run_nightly(datetime(2026, 12, day, 4, 30))
    assert p and p.name.endswith("-nightly.zip")
    p.rename(p.with_name(f"cookbook-backup-202612{day}-043000-nightly.zip"))
backup.prune(2)
assert backup.run_nightly(datetime(2026, 12, 12, 5, 0)) is None   # already made today
names = [i.name for i in backup.list_backups()]
assert [n for n in names if n.endswith("-nightly.zip")] == ["cookbook-backup-20261212-043000-nightly.zip",
                                                           "cookbook-backup-20261211-043000-nightly.zip"], names
assert any(n.endswith("-manual.zip") for n in names) and any(n.endswith("-before-restore.zip") for n in names)
print("backup tests passed on", engine.dialect.name)
