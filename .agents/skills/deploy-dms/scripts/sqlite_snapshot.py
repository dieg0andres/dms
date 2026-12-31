"""Create and verify a paired SQLite and case-document snapshot."""

import hashlib
import os
import pwd
import re
import shutil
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
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        files = inventory(path.parent / DOCUMENTS)
        for table in ("main_casedocument", "main_demandtemplate", "main_demandletter"):
            if table not in tables:  # Backups before introduction of this document type.
                continue
            digest = "NULL" if table == "main_casedocument" else "sha256"
            query = f"SELECT file, size, {digest} FROM {table}"
            if table == "main_demandletter" and any(
                column[1] == "pdf_file" for column in db.execute("PRAGMA table_info(main_demandletter)")
            ):
                # Earlier letters and conversions still in progress only have Word.
                query += " UNION ALL SELECT pdf_file, pdf_size, pdf_sha256 FROM main_demandletter WHERE pdf_file != ''"
            for name, size, expected in db.execute(query):
                # Only look up known relative paths. Never open a path supplied by a DB row.
                item = files.get(name)
                if item is None or item[0] != size:
                    raise RuntimeError("Missing case document or incorrect file size")
                if table != "main_casedocument":
                    with (path.parent / DOCUMENTS / name).open("rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                            raise RuntimeError("Demand document checksum mismatch")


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


def copy_pair(source, staging):
    """Create and verify a private database and document pair in a new directory."""
    staging.mkdir(mode=0o700)
    # DMS saves the case row before writing any uploads. Reserve the writer
    # slot on a separate connection so both copies see one stable set.
    # mode=rw never creates a missing database. Closing releases the lock.
    with closing(sqlite3.connect(source.as_uri() + "?mode=rw", uri=True, timeout=3)) as guard:
        guard.execute("BEGIN IMMEDIATE")
        copy_database(source, staging / "db.sqlite3")
        copy_documents(source.parent / DOCUMENTS, staging / DOCUMENTS)
    verify(staging / "db.sqlite3", standalone=True)


def snapshot(source):
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    with tempfile.TemporaryDirectory(prefix=".dms-backup-", dir=source.parent) as work:
        staging = Path(work) / "pending"
        copy_pair(source, staging)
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
    # A paired snapshot may include an empty private directory. The original
    # release record identifies only SQLite, never a populated document tree.
    contents = set(folder.iterdir())
    documents = folder / DOCUMENTS
    if documents in contents:
        docs = documents.lstat()
        if (
            not stat.S_ISDIR(docs.st_mode)
            or docs.st_uid != os.geteuid()
            or stat.S_IMODE(docs.st_mode) != 0o700
            or any(documents.iterdir())
        ):
            raise ValueError("Retaining snapshot with documents or unexpected directory")
        contents.remove(documents)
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
        or contents != {path}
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
        documents = path.parent / DOCUMENTS
        if documents.exists():
            documents.rmdir()  # Only succeeds for an empty directory.
        path.unlink()
        path.parent.rmdir()
        print(f"Removed verified release snapshot {path}", flush=True)
    check_live()
