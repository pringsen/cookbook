"""Backup and restore of the whole cookbook server (v1.17).

A backup is one .zip file:

  manifest.json        what is in it: format, app version, when, why (manual / nightly / before-restore / uploaded),
                       row counts per table and the number of photos
  db/<table>.json      every row of every table, as a list of {column: value}; dates and times as ISO text
  uploads/<file>       every photo in the uploads folder

It is made from the database tables themselves (Base.metadata), so every table, also ones added later, is in it
without anyone keeping a list: recipes with their history, meals, reviews, twists, cookbooks, the cooking log, the
meal plan, the shopping list, guests, people, settings and Claude connector grants. It works the same on SQLite and
Postgres, so a backup can also move a cookbook from one to the other.

Restoring replaces everything: in one transaction all tables are emptied and filled from the backup, then the
uploads folder is made to match it. Columns the backup doesn't have get their defaults; tables and columns this
version no longer has are skipped. Before a restore, a "before-restore" backup of the current state is made, so a
restore can itself be undone.

Backups are kept in BACKUP_DIR (default /data/backups). A nightly backup runs at the hour set in Settings and only
the newest N nightly backups are kept; manual, uploaded and before-restore backups stay until they are deleted.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import Boolean, Date, DateTime, Float, Integer, func, select, text

from . import config
from .db import Base, SessionLocal, backfill_served_guests, engine, get_setting, set_setting

log = logging.getLogger("cookbook.backup")

FORMAT = "cookbook-backup"
FORMAT_VERSION = 1
KINDS = {"manual": "Made by hand", "nightly": "Nightly", "before-restore": "Before a restore",
         "uploaded": "Uploaded"}
NAME_RE = re.compile(r"^cookbook-backup-[0-9]{8}-[0-9]{6}-[a-z-]+\.zip$")
UPLOAD_RE = re.compile(r"^[A-Za-z0-9._-]+$")
DEFAULT_KEEP = 14
DEFAULT_HOUR = 3
# What the backup list says about each backup, in this order.
SUMMARY = (("recipes", "recipe", "recipes"), ("users", "person", "people"),
           ("cook_logs", "calendar entry", "calendar entries"), ("meal_plan", "planned meal", "planned meals"),
           ("shopping_items", "shopping item", "shopping items"), ("recipe_versions", "saved version",
                                                                    "saved versions"))
_lock = threading.Lock()   # one backup or restore at a time


class BackupError(Exception):
    """Shown to the person as it is."""


def backup_dir() -> Path:
    d = config.BACKUP_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- settings

def nightly_settings(db) -> dict:
    def num(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(get_setting(db, key, str(default)))))
        except ValueError:
            return default
    return {"enabled": get_setting(db, "backup_nightly", "on") != "off",
            "hour": num("backup_hour", DEFAULT_HOUR, 0, 23), "keep": num("backup_keep", DEFAULT_KEEP, 1, 365)}


def save_nightly_settings(db, enabled: bool, hour, keep) -> None:
    set_setting(db, "backup_nightly", "on" if enabled else "off")
    set_setting(db, "backup_hour", str(max(0, min(23, int(hour)))))
    set_setting(db, "backup_keep", str(max(1, min(365, int(keep)))))


# ---------------------------------------------------------------- making a backup

def _plain(v):
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def create(kind: str = "manual", by: str = "") -> Path:
    """Write a new backup into BACKUP_DIR and return its path."""
    if kind not in KINDS:
        raise ValueError(kind)
    with _lock:
        return _create(kind, by)


def _create(kind: str, by: str) -> Path:
    d = backup_dir()
    now = datetime.now()
    name = f"cookbook-backup-{now:%Y%m%d-%H%M%S}-{kind}.zip"
    while (d / name).exists():   # two in the same second
        time.sleep(1)
        now = datetime.now()
        name = f"cookbook-backup-{now:%Y%m%d-%H%M%S}-{kind}.zip"
    counts: dict[str, int] = {}
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            # One read-only transaction, so all tables are from the same moment.
            with engine.connect() as conn, conn.begin():
                for table in Base.metadata.sorted_tables:
                    order = list(table.primary_key.columns) or list(table.columns)
                    rows = [{k: _plain(v) for k, v in r._mapping.items()}
                            for r in conn.execute(table.select().order_by(*order))]
                    counts[table.name] = len(rows)
                    z.writestr(f"db/{table.name}.json", json.dumps(rows, ensure_ascii=False))
            photos = 0
            photo_bytes = 0
            if config.UPLOAD_DIR.is_dir():
                for p in sorted(config.UPLOAD_DIR.iterdir()):
                    if p.is_file() and UPLOAD_RE.match(p.name):
                        z.write(p, f"uploads/{p.name}", compress_type=zipfile.ZIP_STORED)  # JPEGs don't shrink
                        photos += 1
                        photo_bytes += p.stat().st_size
            manifest = {
                "format": FORMAT, "format_version": FORMAT_VERSION, "app_version": config.APP_VERSION,
                "build": config.BUILD_NUMBER, "created_at": now.isoformat(timespec="seconds"), "kind": kind,
                "by": by, "database": engine.dialect.name, "tables": counts, "photos": photos,
                "photo_bytes": photo_bytes,
            }
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(tmp, d / name)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    log.info("Backup %s written (%s recipes, %s photos)", name, counts.get("recipes", 0), photos)
    return d / name


# ---------------------------------------------------------------- reading backups

@dataclass
class Info:
    name: str
    size: int
    created_at: datetime | None
    kind: str
    by: str = ""
    app_version: str = ""
    tables: dict = field(default_factory=dict)
    photos: int = 0
    error: str = ""

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)

    @property
    def summary(self) -> str:
        bits = []
        for table, one, many in SUMMARY:
            n = self.tables.get(table)
            if n is not None:
                bits.append(f"{n} {one if n == 1 else many}")
        bits.append(f"{self.photos} {'photo' if self.photos == 1 else 'photos'}")
        return ", ".join(bits)

    @property
    def size_label(self) -> str:
        n = float(self.size)
        for unit in ("bytes", "KB", "MB", "GB"):
            if n < 1024 or unit == "GB":
                return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
            n /= 1024
        return ""


def read_manifest(path: Path) -> dict:
    """The manifest of a backup file, after checking that it is one. Raises BackupError."""
    try:
        with zipfile.ZipFile(path) as z:
            try:
                m = json.loads(z.read("manifest.json"))
            except KeyError:
                raise BackupError("This file is not a cookbook backup (it has no manifest.json).") from None
    except zipfile.BadZipFile:
        raise BackupError("This file is not a cookbook backup (it is not a .zip file).") from None
    except (OSError, ValueError) as e:
        raise BackupError(f"The backup can't be read ({e.__class__.__name__}).") from None
    if not isinstance(m, dict) or m.get("format") != FORMAT:
        raise BackupError("This file is not a cookbook backup.")
    if int(m.get("format_version", 0)) > FORMAT_VERSION:
        raise BackupError("This backup was made by a newer version of the cookbook. Update the app first.")
    return m


def info(path: Path) -> Info:
    st = path.stat()
    try:
        m = read_manifest(path)
    except BackupError as e:
        return Info(path.name, st.st_size, datetime.fromtimestamp(st.st_mtime), "?", error=str(e))
    try:
        created = datetime.fromisoformat(m.get("created_at", ""))
    except ValueError:
        created = datetime.fromtimestamp(st.st_mtime)
    kind = "uploaded" if path.name.endswith("-uploaded.zip") else m.get("kind", "")
    return Info(path.name, st.st_size, created, kind, m.get("by", ""), m.get("app_version", ""),
                m.get("tables") or {}, int(m.get("photos") or 0))


def list_backups() -> list[Info]:
    d = backup_dir()
    out = [info(p) for p in d.iterdir() if p.is_file() and NAME_RE.match(p.name)]
    return sorted(out, key=lambda i: i.name, reverse=True)


def path_of(name: str) -> Path:
    """The file of a stored backup by its name; refuses anything that isn't one (no paths)."""
    if not NAME_RE.match(name or ""):
        raise BackupError("No such backup.")
    p = backup_dir() / name
    if not p.is_file():
        raise BackupError("No such backup.")
    return p


def delete(name: str) -> None:
    path_of(name).unlink()


def store_upload(src, by: str = "") -> Path:
    """Keep an uploaded backup file (a file object) in BACKUP_DIR, after checking it. Returns its path."""
    d = backup_dir()
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".zip")
    try:
        with os.fdopen(fd, "wb") as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        m = read_manifest(Path(tmp))
        try:
            when = datetime.fromisoformat(m.get("created_at", ""))
        except ValueError:
            when = datetime.now()
        name = f"cookbook-backup-{when:%Y%m%d-%H%M%S}-uploaded.zip"
        if (d / name).exists():
            # The same backup uploaded twice: keep one copy.
            if (d / name).stat().st_size == Path(tmp).stat().st_size:
                Path(tmp).unlink()
                return d / name
            name = f"cookbook-backup-{datetime.now():%Y%m%d-%H%M%S}-uploaded.zip"
        os.replace(tmp, d / name)
        log.info("Backup %s uploaded by %s", name, by)
        return d / name
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def current_counts() -> dict:
    with engine.connect() as conn:
        tables = {t.name: conn.scalar(select(func.count()).select_from(t)) for t in Base.metadata.sorted_tables}
    photos = sum(1 for p in config.UPLOAD_DIR.iterdir() if p.is_file()) if config.UPLOAD_DIR.is_dir() else 0
    return {"tables": tables, "photos": photos}


# ---------------------------------------------------------------- restoring

def _value(col, v):
    """A value from the backup's JSON, as the column wants it."""
    if v is None:
        return None
    t = col.type
    try:
        if isinstance(t, DateTime):
            return datetime.fromisoformat(v) if isinstance(v, str) else v
        if isinstance(t, Date):
            return date.fromisoformat(v[:10]) if isinstance(v, str) else v
        if isinstance(t, Boolean):
            return bool(v)
        if isinstance(t, Integer):
            return int(v)
        if isinstance(t, Float):
            return float(v)
    except (TypeError, ValueError):
        raise BackupError(f"The backup has a value this version can't read in {col.table.name}.{col.name}.") \
            from None
    return v


def _member_ok(name: str) -> bool:
    if name == "manifest.json":
        return True
    folder, _, rest = name.partition("/")
    return folder in ("db", "uploads") and bool(UPLOAD_RE.match(rest))


def restore(path: Path, by: str = "") -> dict:
    """Replace everything with the backup at `path`. Returns {"safety": name of the backup made first,
    "skipped": [tables in the backup this version doesn't have]}. Raises BackupError and changes nothing then."""
    with _lock:
        manifest = read_manifest(path)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            bad = [n for n in names if not n.endswith("/") and not _member_ok(n)]
            if bad:
                raise BackupError(f"The backup contains an unexpected file ({bad[0][:80]}).")
            data = {}
            for n in names:
                if n.startswith("db/") and n.endswith(".json"):
                    try:
                        rows = json.loads(z.read(n))
                    except ValueError:
                        raise BackupError(f"The backup is damaged ({n} can't be read).") from None
                    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                        raise BackupError(f"The backup is damaged ({n}).")
                    data[n[3:-5]] = rows
            if "users" not in data or not data["users"]:
                raise BackupError("The backup has nobody in it to sign in with, so it was not restored.")
            known = {t.name for t in Base.metadata.sorted_tables}
            skipped = sorted(set(data) - known)

            safety = _create("before-restore", by)
            tables = Base.metadata.sorted_tables
            with engine.begin() as conn:
                for t in reversed(tables):
                    conn.execute(t.delete())
                for t in tables:
                    rows = data.get(t.name, [])
                    if not rows:
                        continue
                    cols = {c.name: c for c in t.columns}
                    self_refs = [c.name for c in t.columns if any(fk.column.table is t for fk in c.foreign_keys)]
                    clean = []
                    for r in rows:
                        row = {k: _value(cols[k], v) for k, v in r.items() if k in cols}
                        clean.append(row)
                    later = []
                    if self_refs:   # e.g. a variation that points at a recipe further down: set those afterwards
                        for row in clean:
                            refs = {c: row.get(c) for c in self_refs if row.get(c) is not None}
                            if refs:
                                later.append((row, refs))
                                for c in refs:
                                    row[c] = None
                    for i in range(0, len(clean), 500):
                        conn.execute(t.insert(), clean[i:i + 500])
                    pk = list(t.primary_key.columns)
                    # Keep columns like updated_at as they were (they would otherwise get "now").
                    stamped = [c.name for c in t.columns if c.onupdate is not None or c.server_onupdate is not None]
                    for row, refs in later:
                        keep = {c: row[c] for c in stamped if c in row}
                        conn.execute(t.update().where(*(c == row[c.name] for c in pk)).values(**refs, **keep))
                if engine.dialect.name == "postgresql":
                    _reset_sequences(conn)
                backfill_served_guests(conn)   # a backup from before v1.18 has who was at the table only as text

            # Photos: make the uploads folder match the backup. The old ones are in the safety backup.
            config.UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            wanted = {n[8:] for n in names if n.startswith("uploads/") and not n.endswith("/")}
            for p in config.UPLOAD_DIR.iterdir():
                if p.is_file() and p.name not in wanted:
                    p.unlink()
            for n in names:
                if n.startswith("uploads/") and not n.endswith("/"):
                    dest = config.UPLOAD_DIR / n[8:]
                    with z.open(n) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
    log.info("Restored %s (made %s, app %s) by %s; safety backup %s", path.name, manifest.get("created_at"),
             manifest.get("app_version"), by, safety.name)
    return {"safety": safety.name, "skipped": skipped}


def _reset_sequences(conn) -> None:
    """After inserting rows with their ids, Postgres must hand out ids after the highest one."""
    for t in Base.metadata.sorted_tables:
        for c in t.primary_key.columns:
            if isinstance(c.type, Integer) and c.autoincrement in (True, "auto") and len(t.primary_key.columns) == 1:
                seq = conn.scalar(text("SELECT pg_get_serial_sequence(:t, :c)"), {"t": t.name, "c": c.name})
                if seq:
                    conn.execute(text(f"SELECT setval(:s, COALESCE((SELECT MAX({c.name}) FROM {t.name}), 0) + 1, "
                                      "false)"), {"s": seq})


# ---------------------------------------------------------------- nightly backups

def prune(keep: int) -> list[str]:
    """Delete all but the newest `keep` nightly backups. Returns the names deleted."""
    nightly = [i.name for i in list_backups() if i.name.endswith("-nightly.zip")]
    gone = nightly[keep:]
    for name in gone:
        (backup_dir() / name).unlink(missing_ok=True)
    return gone


def nightly_due(now: datetime, settings: dict, names: list[str]) -> bool:
    """A nightly backup is due once the hour has come and there is none from today yet."""
    if not settings["enabled"] or now.hour < settings["hour"]:
        return False
    today = f"cookbook-backup-{now:%Y%m%d}-"
    return not any(n.startswith(today) and n.endswith("-nightly.zip") for n in names)


def run_nightly(now: datetime | None = None) -> Path | None:
    """Make tonight's backup if it is due. Called every few minutes by the scheduler."""
    now = now or datetime.now()
    with SessionLocal() as db:
        s = nightly_settings(db)
        if db.scalar(select(func.count()).select_from(Base.metadata.tables["users"])) == 0:
            return None   # nothing set up yet
    if not nightly_due(now, s, [i.name for i in list_backups()]):
        return None
    path = create("nightly")
    prune(s["keep"])
    return path


class Scheduler:
    """A background thread that checks every few minutes whether the nightly backup is due."""

    def __init__(self, every: float = 300):
        self.every = every
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread or os.environ.get("BACKUP_SCHEDULER", "true").lower() == "false":
            return
        self._thread = threading.Thread(target=self._loop, name="nightly-backup", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        self._stop.wait(30)   # let the app start first
        while not self._stop.is_set():
            try:
                run_nightly()
            except Exception:  # noqa: BLE001 - keep trying next time, and say why in the log
                log.exception("Nightly backup failed")
            self._stop.wait(self.every)


scheduler = Scheduler()
