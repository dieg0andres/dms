"""Run through ops/manage on the verified DMS checkout. Never applies changes."""

import os
import pwd
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DATABASE = Path("/var/lib/dms/db.sqlite3")


def production_database():
    from django.conf import settings

    db = settings.DATABASES["default"]
    if (
        pwd.getpwuid(os.geteuid()).pw_name != "dms"
        or settings.DEBUG
        or db["ENGINE"] != "django.db.backends.sqlite3"
        or Path(db["NAME"]) != DATABASE
        or DATABASE.resolve(strict=True) != DATABASE
        or not DATABASE.is_file()
        or not DATABASE.stat().st_size
    ):
        raise RuntimeError("Expected the existing production DMS database as dms")
    return DATABASE


def verify(path, *, standalone=False):
    # Only an offline, closed snapshot can be checked without its WAL.
    uri = path.as_uri() + "?mode=ro" + ("&immutable=1" if standalone else "")
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if not db.execute("SELECT 1 FROM django_migrations LIMIT 1").fetchone():
            raise RuntimeError("Missing Django migration history")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError("SQLite integrity check failed")
        if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise RuntimeError("SQLite foreign key check failed")


def snapshot(source):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
        directory = Path(tempfile.mkdtemp(prefix=f"prechange-{stamp}-", dir=source.parent))
        pending = directory / "unverified.sqlite3"
        pending.touch(mode=0o600, exist_ok=False)
        deadline = time.monotonic() + 120

        def check_time(status, remaining, total):
            if time.monotonic() > deadline:
                raise TimeoutError("SQLite backup timed out")

        with closing(sqlite3.connect(pending)) as copy:
            live.backup(copy, pages=256, progress=check_time)

    verify(pending, standalone=True)
    return pending.rename(directory / "db.sqlite3")


def backup():
    path = snapshot(production_database())
    print(f"Verified DMS snapshot at {path}")


def check_live():
    verify(production_database())
    print("DMS integrity and foreign keys verified")
