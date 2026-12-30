"""Exercise the DMS backup helper using temporary databases only."""

import sqlite3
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


if __name__ == "__main__":
    unittest.main()
