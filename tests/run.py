"""Run the test scripts, each in its own process on its own empty database.

    python tests/run.py                  # every tests/test_*.py on SQLite
    python tests/run.py guest photo      # only the scripts whose name contains one of these words
    TEST_POSTGRES_URL=postgresql+psycopg://user:pw@localhost:5432/postgres python tests/run.py
                                         # the same on PostgreSQL: one fresh database per script

Each script is plain Python with asserts (no pytest needed); it fails by raising. Lines in its docstring:
    # needs: seeds/x.py      run that seed script first, on the same database
    # env: KEY=VALUE ...     extra environment variables for that script
"""
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def header(path: Path, key: str) -> list[str]:
    text = path.read_text()
    return [w for m in re.finditer(rf"^# {key}:(.*)$", text, re.M) for w in m.group(1).split()]


def fresh_database(tmp: str) -> tuple[dict, callable]:
    env = {"DATA_DIR": tmp}
    pg = os.environ.get("TEST_POSTGRES_URL", "")
    if not pg:
        return env, lambda: None
    from sqlalchemy import create_engine, text
    name = "cookbook_test_" + uuid.uuid4().hex[:10]
    admin = create_engine(pg, isolation_level="AUTOCOMMIT")
    with admin.connect() as c:
        c.execute(text(f"CREATE DATABASE {name}"))
    env["DATABASE_URL"] = pg.rsplit("/", 1)[0] + "/" + name

    def drop():
        with admin.connect() as c:
            c.execute(text(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)"))
        admin.dispose()
    return env, drop


def run(script: Path) -> tuple[bool, float, str]:
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp:
        env, drop = fresh_database(tmp)
        env = {**os.environ, **env, "PYTHONPATH": f"{ROOT}{os.pathsep}{HERE}"}
        env.update(kv.split("=", 1) for kv in header(script, "env"))
        try:
            for step in [HERE / s for s in header(script, "needs")] + [script]:
                p = subprocess.run([sys.executable, str(step)], cwd=tmp, env=env, capture_output=True, text=True)
                if p.returncode:
                    return False, time.monotonic() - started, f"{step.name} failed:\n{(p.stdout + p.stderr)[-4000:]}"
        finally:
            drop()
    return True, time.monotonic() - started, ""


def main(words: list[str]) -> int:
    scripts = sorted(p for p in HERE.glob("test_*.py") if not words or any(w in p.name for w in words))
    db = "PostgreSQL" if os.environ.get("TEST_POSTGRES_URL") else "SQLite"
    print(f"Running {len(scripts)} test scripts on {db}")
    failed = []
    for s in scripts:
        ok, secs, out = run(s)
        print(f"  {'ok  ' if ok else 'FAIL'} {s.name} ({secs:.1f} s)", flush=True)
        if not ok:
            failed.append(s.name)
            print("\n".join("      " + line for line in out.splitlines()))
    print(f"{len(scripts) - len(failed)} passed, {len(failed)} failed" + (f": {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
