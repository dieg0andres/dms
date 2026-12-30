"""Manage private release snapshots through ops/manage. Never write to the live database."""

import os
import pwd
import re
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DATABASE = Path("/var/lib/dms/db.sqlite3")
# DMS currently uses test data on the VPS. Disable before accepting real data.
DEVELOPMENT_CLEANUP = True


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


def _checked_snapshot(source, record):
    """Match the exact path and file identity captured at backup time."""
    name, identity = record.rstrip("\n").split()
    path = Path(name)
    folder = path.parent
    if (
        folder.parent != source.parent
        or not re.fullmatch(r"prechange-[0-9]{8}T[0-9]{6}Z-[a-z0-9_]{8}", folder.name)
        or path.name != "db.sqlite3"
        or path.resolve(strict=True) != path
    ):
        raise ValueError("Unexpected DMS snapshot path")
    directory = folder.stat()
    info = path.stat()
    if (
        identity != f"{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}"
        or not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or path.samefile(source)
        or info.st_uid != os.geteuid()
        or directory.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o600
        or stat.S_IMODE(directory.st_mode) != 0o700
        or list(folder.iterdir()) != [path]
    ):
        raise ValueError(f"Snapshot or directory changed. Keeping {path}")
    return path


def cleanup_verified_release(records):
    """Only the deploy skill calls this after all release checks have passed."""
    if not DEVELOPMENT_CLEANUP:
        raise RuntimeError("Development snapshot cleanup is disabled")
    source = production_database()
    verify(source)
    # Validate the complete batch before removing the first backup.
    records = list(records)
    paths = [_checked_snapshot(source, record) for record in records]
    if not paths or len(set(paths)) != len(paths):
        raise ValueError("Missing or duplicate release snapshot records")
    for path in paths:
        verify(path, standalone=True)
    # Integrity scans can take time. Recheck identity just before each unlink.
    for record in records:
        path = _checked_snapshot(source, record)
        path.unlink()
        path.parent.rmdir()
        print(f"Removed verified release snapshot {path}", flush=True)
    check_live()
