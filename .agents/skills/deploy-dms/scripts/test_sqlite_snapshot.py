"""Exercise the DMS backup helper using temporary databases only."""

import hashlib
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
        self.documents = self.directory / "case-documents"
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
            self.assertTrue((path.parent / "case-documents").is_dir())
            self.assertFalse(self.documents.exists())
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            uri = path.as_uri() + "?mode=ro&immutable=1"
            with closing(sqlite3.connect(uri, uri=True)) as copy:
                self.assertEqual(copy.execute("SELECT COUNT(*) FROM sample").fetchone(), (count,))

    def add_document(self):
        relative = "DMS-000001/letter.docx"
        document = self.documents / relative
        document.parent.mkdir(parents=True)
        document.write_bytes(b"sample")
        with self.db:
            self.db.execute("CREATE TABLE main_casedocument(file TEXT, size INTEGER)")
            self.db.execute("INSERT INTO main_casedocument VALUES (?, 6)", (relative,))
        return document

    def test_snapshot_contains_all_documents_and_is_independent_after_changes(self):
        document = self.add_document()
        document.chmod(0o644)
        (self.documents / "empty").mkdir()
        (self.documents / ".extra").write_bytes(b"also copied")
        path = helper.snapshot(self.source)
        first = path.parent / "case-documents"
        document.write_bytes(b"second")
        second = helper.snapshot(self.source).parent / "case-documents"
        document.unlink()
        name = document.relative_to(self.documents)
        self.assertEqual((first / name).read_bytes(), b"sample")
        self.assertEqual((second / name).read_bytes(), b"second")
        self.assertTrue((first / "empty").is_dir())
        self.assertEqual((first / ".extra").read_bytes(), b"also copied")
        for directory in (first, (first / name).parent, first / "empty"):
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        self.assertEqual((first / name).stat().st_mode & 0o777, 0o600)
        helper.verify(path, standalone=True)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as copy:
            self.assertEqual(copy.execute("SELECT file FROM main_casedocument").fetchone()[0], str(name))
        (first / name).unlink()
        with self.assertRaisesRegex(RuntimeError, "Missing case document"):
            helper.verify(path, standalone=True)

    def test_master_and_letter_files_are_required_in_snapshots(self):
        self.documents.mkdir()
        for table in ("main_demandtemplate", "main_demandletter"):
            with self.subTest(table=table):
                name = f"{table}.docx"
                with self.db:
                    self.db.execute(f"CREATE TABLE {table}(file TEXT, size INTEGER, sha256 TEXT)")
                    self.db.execute(f"INSERT INTO {table} VALUES (?, 3, ?)", (name, hashlib.sha256(b"doc").hexdigest()))
                with self.assertRaisesRegex(RuntimeError, "Missing case document"):
                    helper.snapshot(self.source)
                (self.documents / name).write_bytes(b"doc")
                path = helper.snapshot(self.source)
                copy = path.parent / "case-documents" / name
                self.assertEqual(copy.read_bytes(), b"doc")
                copy.write_bytes(b"bad")
                with self.assertRaisesRegex(RuntimeError, "checksum"):
                    helper.verify(path, standalone=True)

    def test_missing_size_mismatched_and_unsafe_references_do_not_publish(self):
        document = self.add_document()
        document.write_bytes(b"short")
        for path in (document.relative_to(self.documents), "../outside", document, "absent.txt"):
            with self.db:
                self.db.execute("UPDATE main_casedocument SET file=?", (str(path),))
            with self.subTest(path=path), self.assertRaisesRegex(RuntimeError, "Missing case document"):
                helper.snapshot(self.source)
        self.assertFalse(list(self.directory.glob("prechange-*")))
        self.assertFalse(list(self.directory.glob(".dms-backup-*")))

    def test_paired_letter_snapshots_check_the_pdf_once_it_is_saved(self):
        self.documents.mkdir()
        word = self.documents / "letter.docx"
        word.write_bytes(b"doc")
        with self.db:
            self.db.execute("CREATE TABLE main_demandletter(file, size, sha256, pdf_file, pdf_size, pdf_sha256)")
            self.db.execute("INSERT INTO main_demandletter VALUES (?, 3, ?, '', NULL, '')",
                            (word.name, hashlib.sha256(b"doc").hexdigest()))
        helper.snapshot(self.source)
        with self.db:
            self.db.execute("UPDATE main_demandletter SET pdf_file='letter.pdf', pdf_size=3, pdf_sha256=?",
                            (hashlib.sha256(b"pdf").hexdigest(),))
        with self.assertRaisesRegex(RuntimeError, "Missing case document"):
            helper.snapshot(self.source)
        (self.documents / "letter.pdf").write_bytes(b"pdf")
        saved = helper.snapshot(self.source)
        copy = saved.parent / "case-documents" / "letter.pdf"
        self.assertEqual(copy.read_bytes(), b"pdf")
        copy.write_bytes(b"bad")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            helper.verify(saved, standalone=True)

    def test_no_links_or_special_files(self):
        self.documents.symlink_to(self.directory)
        with self.assertRaises(RuntimeError):
            helper.snapshot(self.source)
        self.documents.unlink()
        self.documents.mkdir()
        link = self.documents / "not-a-document"
        for target in (self.directory, self.source):
            link.symlink_to(target)
            with self.assertRaises(RuntimeError):
                helper.snapshot(self.source)
            link.unlink()
        os.mkfifo(link)
        with self.assertRaises(RuntimeError):
            helper.snapshot(self.source)
        self.assertFalse(list(self.directory.glob("prechange-*")))

    def test_corrupt_or_incomplete_copies_are_never_published(self):
        self.add_document()
        good = helper.snapshot(self.source)
        with patch.object(helper.shutil, "copyfileobj", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                helper.snapshot(self.source)
        with patch.object(helper.shutil, "copyfileobj", side_effect=lambda src, dst: dst.write(b"broken")):
            with self.assertRaisesRegex(RuntimeError, "copy verification"):
                helper.snapshot(self.source)
        self.assertEqual(list(self.directory.glob("prechange-*")), [good.parent])
        helper.verify(good, standalone=True)
        self.assertFalse(list(self.directory.glob(".dms-backup-*")))

    def test_changes_during_copy_are_blocked_or_detected(self):
        self.add_document()
        self.db.execute("PRAGMA busy_timeout=0")
        copy = helper.copy_documents

        def concurrent_write(root, target):
            with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                self.db.execute("BEGIN IMMEDIATE")
            copy(root, target)

        with patch.object(helper, "copy_documents", side_effect=concurrent_write):
            good = helper.snapshot(self.source)
        with self.db:
            self.db.execute("INSERT INTO sample VALUES (1)")

        def change_tree(src, dst):
            dst.write(src.read())
            (self.documents / "unexpected").touch()

        with patch.object(helper.shutil, "copyfileobj", side_effect=change_tree):
            with self.assertRaisesRegex(RuntimeError, "changed during backup"):
                helper.snapshot(self.source)
        self.assertEqual(list(self.directory.glob("prechange-*")), [good.parent])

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

    def test_cleanup_preserves_all_snapshots_when_one_contains_files(self):
        first = helper.snapshot(self.source)
        self.add_document()
        last = helper.snapshot(self.source)
        with self.assertRaisesRegex(ValueError, "Retaining"):
            self.cleanup(self.record(first), self.record(last))
        self.assertTrue(first.exists())
        self.assertTrue(last.exists())
        self.assertTrue((last.parent / "case-documents/DMS-000001/letter.docx").is_file())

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
