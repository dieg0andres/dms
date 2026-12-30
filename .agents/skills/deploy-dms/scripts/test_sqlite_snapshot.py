"""Exercise the DMS backup helper using temporary databases only."""

import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import sqlite_snapshot as helper


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name).resolve()
        self.source = self.directory / "db.sqlite3"
        self.db = sqlite3.connect(self.source)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE django_migrations(id INTEGER PRIMARY KEY);
            INSERT INTO django_migrations VALUES (1);
            CREATE TABLE sample(ref INTEGER REFERENCES django_migrations(id));
            PRAGMA wal_checkpoint(TRUNCATE);
        """)

    def test_private_standalone_snapshots_include_committed_wal(self):
        with self.db:
            self.db.execute("INSERT INTO sample VALUES (1)")
        self.assertGreater(Path(f"{self.source}-wal").stat().st_size, 0)
        first = helper.snapshot(self.source)
        with self.db:
            self.db.execute("DELETE FROM sample")
        second = helper.snapshot(self.source)
        self.assertNotEqual(first, second)
        for path, count in ((first, 1), (second, 0)):
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            uri = path.as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as copy:
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM sample").fetchone(), (count,))

    def test_invalid_foreign_key_never_passes(self):
        with self.db:
            self.db.execute("INSERT INTO sample VALUES (2)")
        with self.assertRaisesRegex(RuntimeError, "foreign key"):
            helper.snapshot(self.source)
        self.assertFalse(list(self.directory.glob("*/db.sqlite3")))

    def test_empty_history_never_passes(self):
        with self.db:
            self.db.execute("DELETE FROM django_migrations")
        with self.assertRaisesRegex(RuntimeError, "history"):
            helper.snapshot(self.source)
        self.assertFalse(list(self.directory.glob("*/db.sqlite3")))

    def test_missing_source_is_never_created(self):
        missing = self.directory / "missing.sqlite3"
        with self.assertRaises(sqlite3.OperationalError):
            helper.snapshot(missing)
        self.assertFalse(missing.exists())

    def test_wrong_django_database_is_rejected(self):
        db = {"ENGINE": "django.db.backends.sqlite3", "NAME": self.source}
        settings = SimpleNamespace(DEBUG=False, DATABASES={"default": db})
        with (
            patch("django.conf.settings", settings),
            patch.object(helper.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="dms")),
        ):
            with self.assertRaisesRegex(RuntimeError, "production"):
                helper.backup()
        self.assertFalse(list(self.directory.glob("prechange-*")))

    def record(self, path):
        info = path.stat()
        return f"{path} {info.st_dev}:{info.st_ino}:{info.st_ctime_ns}\n"

    def cleanup(self, *records, enabled=True):
        with (
            patch.object(helper, "production_database", return_value=self.source),
            patch.object(helper, "DEVELOPMENT_CLEANUP", enabled),
        ):
            helper.cleanup_verified_release(iter(records))

    def test_only_current_snapshots_are_removed(self):
        older = helper.snapshot(self.source)
        online = helper.snapshot(self.source)
        final = helper.snapshot(self.source)
        with self.db:
            self.db.execute("INSERT INTO sample VALUES (1)")
        self.cleanup(self.record(online), self.record(final))
        self.assertFalse(online.parent.exists())
        self.assertFalse(final.parent.exists())
        self.assertTrue(older.is_file())
        self.assertTrue(self.source.is_file())
        self.assertEqual(self.db.execute("SELECT ref FROM sample").fetchall(), [(1,)])

    def test_disabled_or_invalid_cleanup_keeps_entire_batch(self):
        path = helper.snapshot(self.source)
        record = self.record(path)
        with self.assertRaisesRegex(RuntimeError, "disabled"):
            self.cleanup(record, enabled=False)
        for records in ((), (record, record), (record, self.record(self.source)), (record, "bad")):
            with self.subTest(records=records), self.assertRaises(ValueError):
                self.cleanup(*records)
            self.assertTrue(path.is_file())
            self.assertTrue(self.source.is_file())

    def test_reject_changed_or_unexpected_files_before_deleting_any(self):
        first, last = helper.snapshot(self.source), helper.snapshot(self.source)
        records = self.record(first), self.record(last)
        extra = last.parent / "keep"
        extra.touch()
        with self.assertRaises(ValueError):
            self.cleanup(*records)
        extra.unlink()
        last.chmod(0o644)
        with self.assertRaises(ValueError):
            self.cleanup(self.record(first), self.record(last))
        self.assertTrue(first.exists())
        self.assertTrue(last.exists())

    def test_reject_symlink_and_hard_link_to_live_database(self):
        path = helper.snapshot(self.source)
        path.unlink()
        path.symlink_to(self.source)
        with self.assertRaises(ValueError):
            self.cleanup(self.record(path))
        path.unlink()
        path.hardlink_to(self.source)
        with self.assertRaises(ValueError):
            self.cleanup(self.record(path))
        self.assertTrue(path.samefile(self.source))

    def test_refuse_redirected_snapshot_directory(self):
        path = helper.snapshot(self.source)
        record = self.record(path)
        moved = path.parent.rename(self.directory / "unrelated")
        path.parent.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.cleanup(record)
        self.assertTrue((moved / path.name).is_file())

    def test_recheck_identity_after_integrity_scan(self):
        path = helper.snapshot(self.source)
        replacement = helper.snapshot(self.source)
        verify = helper.verify

        def swap_after_scan(candidate, **kwargs):
            verify(candidate, **kwargs)
            if candidate == path:
                replacement.replace(path)

        with patch.object(helper, "verify", side_effect=swap_after_scan):
            with self.assertRaises(ValueError):
                self.cleanup(self.record(path))
        self.assertTrue(path.is_file())

    def test_failed_live_integrity_check_keeps_backup(self):
        path = helper.snapshot(self.source)
        with self.db:
            self.db.execute("INSERT INTO sample VALUES (2)")
        with self.assertRaisesRegex(RuntimeError, "foreign key"):
            self.cleanup(self.record(path))
        self.assertTrue(path.is_file())

    def test_cleanup_script_requires_pinned_release_and_passing_checks(self):
        # Stub the VPS commands in a temporary directory. Only the cleanup
        # invocation can create the marker, from the records passed on stdin.
        def stub(name, body):
            path = self.directory / name
            path.write_text("#!/bin/bash\n" + body + "\n")
            path.chmod(0o700)

        (self.directory / "ops").mkdir()
        stub("git", 'case "$1" in branch) echo master;; rev-parse) echo "$TIP";; status) exit 0;; esac')
        stub("ops/manage", 'case "$1" in migrate) test "$FAIL" != migrate;; shell) cat > marker;; esac')
        stub("ops/verify-webapp", 'test "$FAIL" != web')
        script = Path(__file__).resolve().with_name("cleanup_verified.sh")
        marker = self.directory / "marker"
        sha = "a" * 40
        env = dict(os.environ, PATH=f"{self.directory}:{os.environ['PATH']}", TIP=sha)
        for failure in ("drift", "migrate", "web", ""):
            result = subprocess.run(
                ["bash", script, "b" * 40 if failure == "drift" else sha, "first record", "last record"],
                cwd=self.directory, env=dict(env, FAIL=failure), capture_output=True, text=True,
            )
            if failure:
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(marker.exists())
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(marker.read_text(), "first record\nlast record\n")


if __name__ == "__main__":
    unittest.main()
