"""Runtime configuration, read from environment variables."""
import os
import secrets
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
UPLOAD_DIR = DATA_DIR / "uploads"
# Backups (app/backup.py). Point it at another dataset to keep backups apart from the data they back up.
BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", "") or DATA_DIR / "backups")

# Default to a local SQLite file so the app also runs without Postgres (dev / tiny installs).
DATABASE_URL = os.environ.get("DATABASE_URL") or f"sqlite:///{DATA_DIR / 'cookbook.db'}"

# Optional: AI settings can also be set in the web UI (Settings page). Env wins if set.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
AI_MODEL = os.environ.get("AI_MODEL", "").strip()
DEFAULT_AI_MODEL = "claude-opus-5-5"

# Set to "true" when the app is served over HTTPS (e.g. behind a reverse proxy) so cookies are Secure.
SECURE_COOKIES = os.environ.get("SECURE_COOKIES", "false").lower() == "true"

TIMEZONE = os.environ.get("TZ", "UTC")

# Which build this is, shown at the bottom of every page. Baked into the image by the GitHub Actions build
# (Dockerfile build args); a local `docker build` without them shows "local build".
APP_VERSION = "1.19"
BUILD_NUMBER = os.environ.get("BUILD_NUMBER", "").strip()
BUILD_SHA = os.environ.get("BUILD_SHA", "").strip()[:7]
BUILD_DATE = os.environ.get("BUILD_DATE", "").strip()   # ISO 8601, UTC

# Claude connector (MCP). PUBLIC_URL is the address the app is reached at from the internet, e.g.
# https://cookbook.example.com. If empty, it is worked out from each request (X-Forwarded-* headers).
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
MCP_ENABLED = os.environ.get("MCP_ENABLED", "true").lower() != "false"
# Hosts an OAuth app may send you back to after you approve it. Claude's are allowed by default; add more
# separated by commas, or "*" to allow any (not recommended).
MCP_REDIRECT_HOSTS = ["claude.ai", "claude.com", "localhost", "127.0.0.1"] + [
    h.strip().lower() for h in os.environ.get("MCP_REDIRECT_HOSTS", "").split(",") if h.strip()]

# Sign in with Google (optional; see TRUENAS.md). Both must be set to show the button.
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
GOOGLE_CLIENT_SECRET = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()


def _allowed_emails(raw: str) -> list[tuple[str, str]]:
    """"anna@gmail.com=anna, ben@gmail.com, @example.com" -> [(address or @domain, username or "")]."""
    out = []
    for item in raw.replace(";", ",").replace("\n", ",").split(","):
        email, _, username = item.strip().partition("=")
        if email.strip():
            out.append((email.strip().lower(), username.strip().lower()))
    return out


# Google accounts that may sign in without being linked first. "address=username" links to that existing user.
GOOGLE_ALLOWED_EMAILS = _allowed_emails(os.environ.get("GOOGLE_ALLOWED_EMAILS", ""))


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def secret_key() -> str:
    """SECRET_KEY from env, else a random key generated once and kept in the data folder."""
    env = os.environ.get("SECRET_KEY", "").strip()
    if env:
        return env
    ensure_dirs()
    path = DATA_DIR / ".secret_key"
    if path.exists():
        return path.read_text().strip()
    key = secrets.token_urlsafe(48)
    path.write_text(key)
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return key
