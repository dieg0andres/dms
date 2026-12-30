"""Guard local DMS data operations. Always run with this checkout's .venv."""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from runpy import run_path

import django
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
snapshots = run_path(str(ROOT / ".agents/skills/deploy-dms/scripts/sqlite_snapshot.py"))


def development_database(directory=ROOT):
    os.environ.pop("SQLITE_PATH", None)
    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    source = directory / "db.sqlite3"
    documents = directory / "case-documents"
    if directory != ROOT:
        # Only the rehearsal child uses a different location. Django derives
        # MEDIA_ROOT from this same path before loading the application.
        os.environ["SQLITE_PATH"] = str(source)
    db = settings.DATABASES["default"]
    if (
        Path.cwd() != ROOT or not settings.DEBUG
        or db["ENGINE"] != "django.db.backends.sqlite3" or Path(db["NAME"]) != source
        or not source.is_file() or source.resolve() != source or source.stat().st_nlink != 1
        or settings.MEDIA_ROOT != documents or documents.is_symlink()
    ):
        raise SystemExit("Expected this development checkout's own SQLite file and case-documents.")
    django.setup()
    return source


def staging_directory(value):
    path = Path(value)
    if (
        path.parent.parent != ROOT or not path.parent.name.startswith(".dms-backup-")
        or path.name != "pending" or path.resolve() != path
    ):
        raise argparse.ArgumentTypeError("Expected a private temporary directory inside this checkout.")
    return path


def require_master():
    if not (ROOT / ".git").is_dir() or subprocess.check_output(
        ["git", "branch", "--show-current"], text=True
    ).strip() != "master":
        raise SystemExit("Run this operation from the main checkout on master.")


def backup(source):
    path = snapshots["snapshot"](source)
    print(f"Verified development database and case documents in {path.parent}", flush=True)
    return path


def record_ids():
    # Check real DMS rows across schema changes without logging any record contents.
    with connection.cursor() as cursor:
        tables = connection.introspection.table_names(cursor)
        result = {}
        for table in tables:
            if table.startswith("main_"):
                cursor.execute(f"SELECT id FROM {connection.ops.quote_name(table)}")
                result[table] = {row[0] for row in cursor}
        return result


def apply_migrations(source):
    before = record_ids()
    call_command("migrate", interactive=False)
    call_command("migrate", check_unapplied=True, interactive=False)
    snapshots["verify"](source)
    after = record_ids()
    for table, ids in before.items():
        if ids.difference(after.get(table, set())):
            raise SystemExit(f"Existing records missing from {table}. Review the migration.")


def revision(source):
    # The backup releases its writer lock before rehearsal. Check for other
    # commits on this same connection and changes to files before proceeding.
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA data_version")
        version, = cursor.fetchone()
    return source.stat().st_ino, version, snapshots["inventory"](source.parent / "case-documents")


def migrate_master(source):
    snapshots["verify"](source)
    executor = MigrationExecutor(connection)
    plan = executor.migration_plan(executor.loader.graph.leaf_nodes())
    if not plan:
        print("Local master has no pending migrations.")
        return
    if any(backwards for _, backwards in plan):
        raise SystemExit("Refusing a backward migration on local master.")

    call_command("migrate", plan=True, interactive=False)
    original = revision(source)
    saved = backup(source)
    try:
        # The task's original snapshot can be stale by merge time. Rehearse
        # against today's data in a fresh Django process, leaving the backup intact.
        with tempfile.TemporaryDirectory(prefix=".dms-backup-", dir=ROOT) as work:
            trial = Path(work) / "pending"
            shutil.copytree(saved.parent, trial)
            print("Rehearsing on an isolated copy of local master.", flush=True)
            subprocess.run([sys.executable, __file__, "rehearse", trial], check=True)
        if revision(source) != original:
            raise SystemExit("Local data changed during rehearsal. Pause writes and review the new state.")
        print("Rehearsal passed. Applying migrations to local master.", flush=True)
        apply_migrations(source)
    except (Exception, SystemExit):
        print(f"Stop and inspect local master. Pre-migration backup retained in {saved.parent}.",
              file=sys.stderr)
        raise
    print("Verified local master migrations, existing DMS record IDs and document references.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for action in ("copy", "rehearse"):
        commands.add_parser(action).add_argument("directory", type=staging_directory)
    for action in ("init-task", "backup", "check", "migrate"):
        commands.add_parser(action)
    args = parser.parse_args()
    source = development_database(args.directory if args.action == "rehearse" else ROOT)
    if args.action == "backup":
        backup(source)
    elif args.action == "init-task":
        if not (ROOT / ".git").is_file() or ROOT.parent.name != ".worktrees":
            raise SystemExit("Task initialization requires a separate task checkout.")
        call_command("migrate", interactive=False)
        snapshots["verify"](source)
    elif args.action == "check":
        snapshots["verify"](source)
        call_command("migrate", plan=True, check_unapplied=True, interactive=False)
    elif args.action == "copy":
        require_master()
        snapshots["copy_pair"](source, args.directory)
    elif args.action == "rehearse":
        require_master()
        snapshots["verify"](source)
        apply_migrations(source)
    elif args.action == "migrate":
        require_master()
        migrate_master(source)


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
