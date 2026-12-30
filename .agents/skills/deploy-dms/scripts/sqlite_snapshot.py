"""Create and verify a paired SQLite and case-document snapshot."""

import hashlib
import os
import pwd
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DATABASE = Path("/var/lib/dms/db.sqlite3")
DOCUMENTS = "case-documents"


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
        or Path(settings.MEDIA_ROOT) != DATABASE.parent / DOCUMENTS
    ):
        raise RuntimeError("Expected the existing production DMS database as dms")
    return DATABASE


def inventory(root):
    """Only regular files and directories. No links to data outside the tree."""
    items = {}
    try:
        root_stat = root.lstat()
    except FileNotFoundError:
        return items  # No uploads yet or a database predating the document table.
    if not stat.S_ISDIR(root_stat.st_mode):
        raise RuntimeError("Expected a real case-documents directory")

    def visit(directory):
        for path in directory.iterdir():
            info = path.lstat()
            key = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                items[key] = None
                visit(path)
            elif stat.S_ISREG(info.st_mode):
                items[key] = (info.st_size, info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
            else:
                raise RuntimeError("Unsafe link or special file in case-documents")

    visit(root)
    return items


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
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='main_casedocument'").fetchone():
            files = inventory(path.parent / DOCUMENTS)
            for name, size in db.execute("SELECT file, size FROM main_casedocument"):
                # Only look up known relative paths. Never open a path supplied by a DB row.
                item = files.get(name)
                if item is None or item[0] != size:
                    raise RuntimeError("Missing case document or incorrect file size")


def copy_documents(root, target):
    before = inventory(root)
    target.mkdir(mode=0o700)
    for name, info in before.items():
        destination = target / name
        if info is None:
            destination.mkdir(mode=0o700)
            continue
        with (root / name).open("rb") as original, destination.open("xb") as copy:
            os.fchmod(copy.fileno(), 0o600)
            shutil.copyfileobj(original, copy)
        with (root / name).open("rb") as original, destination.open("rb") as saved:
            if hashlib.file_digest(original, "sha256").digest() != hashlib.file_digest(saved, "sha256").digest():
                raise RuntimeError("Case document copy verification failed")
    if inventory(root) != before:
        raise RuntimeError("Case documents changed during backup")


def copy_database(source, pending):
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as live:
        pending.touch(mode=0o600, exist_ok=False)
        deadline = time.monotonic() + 120

        def check_time(status, remaining, total):
            if time.monotonic() > deadline:
                raise TimeoutError("SQLite backup timed out")

        with closing(sqlite3.connect(pending)) as copy:
            live.backup(copy, pages=256, progress=check_time)


def snapshot(source):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with tempfile.TemporaryDirectory(prefix=".dms-backup-", dir=source.parent) as work:
        staging = Path(work) / "pending"
        staging.mkdir(mode=0o700)
        # DMS saves the case row before writing any uploads. Reserve the writer
        # slot on a separate connection so both copies see one stable set.
        # mode=rw never creates a missing database. Closing releases the lock.
        with closing(sqlite3.connect(source.as_uri() + "?mode=rw", uri=True, timeout=3)) as guard:
            guard.execute("BEGIN IMMEDIATE")
            copy_database(source, staging / "db.sqlite3")
            copy_documents(source.parent / DOCUMENTS, staging / DOCUMENTS)

        verify(staging / "db.sqlite3", standalone=True)
        # The final directory only becomes visible once both parts pass.
        suffix = Path(work).name.removeprefix(".dms-backup-")
        directory = source.parent / f"prechange-{stamp}-{suffix}"
        staging.rename(directory)
        return directory / "db.sqlite3"


def backup():
    path = snapshot(production_database())
    print(f"Verified DMS database and case documents in {path.parent}")


def check_live():
    verify(production_database())
    print("DMS integrity, foreign keys and case document references verified")
