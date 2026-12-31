"""Exercise the real task and migration tools against disposable DMS checkouts."""

import os
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = "DJANGO_DEBUG=True\nDJANGO_SECRET_KEY=only-in-temporary-fixture\n"
SEED = """
import hashlib
from django.core.files.base import ContentFile
from main.models import Case, CaseDocument, DemandLetter, DemandTemplate, InsuranceCompany, MedicalServiceProvider

provider = MedicalServiceProvider.objects.create(name="Clinic", short_name="Clinic", address="Demo", tax_id="000000001")
insurer = InsuranceCompany.objects.create(short_name="Test", address="Demo", contact_name="Sample")
insurer.names.create(name="Sample Insurance")
case = Case.objects.create(
    provider=provider, insurance_company=insurer, patient_first_name="Test", patient_last_name="Sample",
    policyholder_is_patient=True, claim_number="Example", date_of_loss="2026-01-01",
    service_start="2026-01-02", service_end="2026-01-02", provider_charge=10, amount_paid=0,
)
CaseDocument.objects.create(case=case, kind="ledger", filename="test.txt", size=4,
                            content_type="text/plain", file=ContentFile(b"test", name="test.txt"))
template = DemandTemplate.objects.create(filename="test.docx", file=ContentFile(b"doc", name="test.docx"),
                                         size=3, sha256=hashlib.sha256(b"doc").hexdigest(), active=True)
DemandLetter.objects.create(case=case, template=template, size=6, sha256=hashlib.sha256(b"letter").hexdigest(),
                            file=ContentFile(b"letter", name="letter.docx"))
"""


class DevelopmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.base = Path(temp.name).resolve() / "base"
        cls.env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("GIT_", "DJANGO_")) and k not in ("SQLITE_PATH", "PYTHONPATH")}
        cls.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file")
        # Copy only application code. Never read the actual development data or .env.
        files = [
            ".gitignore", "manage.py", "tools/dev_data.py", "tools/task", "tools/integrate",
            "tools/dev", "tools/backup",
            ".agents/skills/deploy-dms/scripts/sqlite_snapshot.py",
        ]
        for directory in ("config", "main", "main/migrations"):
            files.extend(path.relative_to(ROOT) for path in (ROOT / directory).glob("*.py"))
        for path in files:
            (cls.base / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / path, cls.base / path)
        (cls.base / ".venv").symlink_to((ROOT / ".venv").resolve())
        (cls.base / ".env").write_text(SETTINGS)
        # Avoid recursively invoking this test suite during the simulated integration.
        check = cls.base / "tools/check"
        check.write_text("#!/bin/sh\nexec .venv/bin/python tools/dev_data.py check\n")
        check.chmod(0o755)
        for args in (
            ["git", "init", "-b", "master"],
            ["git", "config", "user.name", "Test"],
            ["git", "config", "user.email", "test@example.invalid"],
            ["git", "add", "."],
            ["git", "commit", "-m", "Base"],
            [".venv/bin/python", "manage.py", "migrate", "--noinput"],
            [".venv/bin/python", "manage.py", "shell", "-c", SEED],
        ):
            subprocess.run(args, cwd=cls.base, env=cls.env, check=True, stdout=subprocess.DEVNULL)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo = self.root / "local master"
        shutil.copytree(self.base, self.repo, symlinks=True)
        self.task = self.repo / ".worktrees/feature"
        self.source = self.repo / "db.sqlite3"
        self.documents = self.repo / "case-documents"

    def command(self, *args, cwd=None, success=True):
        env = dict(self.env, SQLITE_PATH=str(self.root / "wrong.sqlite3"))
        result = subprocess.run(args, cwd=cwd or self.repo, env=env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.assertEqual(result.returncode == 0, success, result.stdout)
        self.assertFalse((self.root / "wrong.sqlite3").exists())
        return result.stdout.strip()

    def query(self, folder, sql):
        with closing(sqlite3.connect(folder / "db.sqlite3")) as db, db:
            return db.execute(sql).fetchall()

    def manual_backup(self):
        before = set(self.repo.glob("prechange-*"))
        self.command("./tools/backup")
        saved, = set(self.repo.glob("prechange-*")) - before
        return saved

    def add_migration(self, folder, operation):
        migration = folder / "main/migrations/9999_example.py"
        (leaf,), = self.query(folder, "SELECT name FROM django_migrations WHERE app='main' ORDER BY id DESC LIMIT 1")
        migration.write_text(f"""from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [("main", {leaf!r})]
    operations = [{operation}]
""")

    def test_private_copy_includes_committed_wal_and_all_files(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            with db:
                db.execute("UPDATE main_insurancecompany SET short_name='Current'")
            self.command("./tools/task", "feature")
        self.assertEqual(self.query(self.task, "SELECT short_name FROM main_insurancecompany"), [("Current",)])
        self.assertEqual(self.query(self.task, "SELECT COUNT(*) FROM main_case"), [(1,)])
        self.assertNotEqual((self.task / ".env").read_text(), SETTINGS)
        self.assertFalse((self.task / "db.sqlite3").samefile(self.source))
        for name in (".env", "db.sqlite3"):
            self.assertEqual((self.task / name).stat().st_mode & 0o777, 0o600)
        files = [path for path in self.documents.rglob("*") if path.is_file()]
        self.assertEqual(len(files), 3)
        for original in files:
            copy = self.task / original.relative_to(self.repo)
            self.assertEqual(copy.read_bytes(), original.read_bytes())
            self.assertFalse(copy.samefile(original))
            copy.unlink()
            self.assertTrue(original.is_file())
        self.assertFalse(list(self.repo.glob("prechange-*")))
        self.assertEqual(self.command("git", "status", "--porcelain", cwd=self.task), "")
        self.command("./tools/task", "feature", success=False)
        self.command(".venv/bin/python", "tools/dev_data.py", "migrate", cwd=self.task, success=False)

    def test_empty_is_explicit_and_still_migrated(self):
        self.command("./tools/task", "--empty", "feature")
        self.assertEqual(self.query(self.task, "SELECT COUNT(*) FROM main_case"), [(0,)])
        self.assertEqual(self.query(self.task, "SELECT COUNT(*) FROM main_demandtemplate"), [(0,)])
        self.assertFalse(list((self.task / "case-documents").iterdir()))
        self.command(".venv/bin/python", "tools/dev_data.py", "check", cwd=self.task)
        self.assertEqual(self.query(self.repo, "SELECT COUNT(*) FROM main_case"), [(1,)])

    def test_preview_and_backup_reject_task_pointing_to_master(self):
        self.command("./tools/task", "feature")
        self.command("./tools/backup", cwd=self.task)
        backup, = self.task.glob("prechange-*")
        self.assertFalse((self.task / ".dms-backup-history").exists())
        self.assertEqual(self.query(backup, "SELECT COUNT(*) FROM main_case"), [(1,)])
        self.assertTrue((backup / "case-documents").is_dir())
        with (self.task / ".env").open("a") as settings:
            settings.write(f"SQLITE_PATH={self.source}\n")
        # An invalid port also prevents starting a server if the guard regresses.
        for args in (("./tools/dev", "invalid"), ("./tools/backup",)):
            result = self.command(*args, cwd=self.task, success=False)
            self.assertIn("Expected this development checkout", result)
        self.assertFalse(list(self.repo.glob("prechange-*")))
        self.assertEqual(list(self.task.glob("prechange-*")), [backup])

    def test_rotation_waits_for_a_successful_new_pair(self):
        first = self.manual_backup()
        second = self.manual_backup()
        document = next(path for path in self.documents.rglob("*") if path.is_file())
        data = document.read_bytes()
        document.unlink()
        self.command("./tools/backup", success=False)
        self.assertEqual(set(self.repo.glob("prechange-*")), {first, second})
        document.write_bytes(data)
        third = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {second, third})
        history = self.repo / ".dms-backup-history"
        self.assertEqual({p.name for p in history.iterdir()}, {second.name, third.name})
        for saved in (second, third):
            self.assertEqual((saved / document.relative_to(self.repo)).read_bytes(), data)
            self.assertEqual(self.query(saved, "SELECT COUNT(*) FROM main_case"), [(1,)])
        self.assertEqual(self.command("git", "status", "--porcelain"), "")

    def test_rotation_skips_changed_redirected_and_unrecorded_pairs(self):
        changed = self.manual_backup()
        legacy = self.repo / "prechange-20260101T010101Z-legacy01"
        shutil.copytree(changed, legacy)
        extra = changed / "case-documents" / "extra"
        extra.write_text("keep")
        redirected = self.manual_backup()
        outside = redirected.rename(self.root / "outside")
        redirected.symlink_to(outside, target_is_directory=True)
        first = self.manual_backup()
        second = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {changed, legacy, redirected, first, second})
        third = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {changed, legacy, redirected, second, third})
        self.assertTrue(redirected.is_symlink())
        self.assertTrue((outside / "db.sqlite3").is_file())
        self.assertEqual(extra.read_text(), "keep")

    def test_invalid_source_stops_before_creating_a_branch(self):
        env = self.repo / ".env"
        for config in (SETTINGS.replace("True", "False"), SETTINGS + "SQLITE_PATH=elsewhere.sqlite3\n"):
            env.write_text(config)
            self.command("./tools/task", "feature", success=False)
        env.write_text(SETTINGS)
        actual = self.source.rename(self.repo / "saved.sqlite3")
        self.command("./tools/task", "feature", success=False)
        self.assertFalse(self.source.exists())
        self.source.symlink_to(actual)
        self.command("./tools/task", "feature", success=False)
        self.source.unlink()
        actual.rename(self.source)
        next(self.documents.rglob("*.docx")).unlink()
        self.assertIn("Missing case document", self.command("./tools/task", "feature", success=False))
        self.assertFalse(self.task.exists())
        self.assertFalse(list(self.repo.glob(".dms-backup-*")))
        self.assertFalse(self.command("git", "branch", "--list", "codex/feature"))
        self.assertFalse((self.repo / "elsewhere.sqlite3").exists())

    def test_integration_migrates_current_master_and_keeps_a_verified_pair(self):
        remote = self.root / "remote.git"
        self.command("git", "clone", "--bare", ".", remote)
        self.command("git", "remote", "add", "github", remote)
        self.command("./tools/task", "feature")
        self.query(self.task, "UPDATE main_insurancecompany SET short_name='Experiment'")
        self.query(self.repo, "UPDATE main_insurancecompany SET short_name='New master edit'")
        self.add_migration(self.task, 'migrations.AddField("insurancecompany", "example", models.IntegerField(default=42))')
        self.command("git", "add", "main/migrations", cwd=self.task)
        self.command("git", "commit", "-m", "New field", cwd=self.task)
        subprocess.run([".venv/bin/python", "manage.py", "migrate", "--noinput"],
                       cwd=self.task, env=self.env, check=True, stdout=subprocess.DEVNULL)
        token = self.command("./tools/integrate", "start", "feature").split()[-1]
        self.command("./tools/task", "during-merge", success=False)
        self.command("./tools/integrate", "merge", token)
        self.command("./tools/integrate", "finish", token)
        backup, = self.repo.glob("prechange-*")
        self.assertEqual(self.query(backup, "SELECT short_name FROM main_insurancecompany"), [("New master edit",)])
        self.assertNotIn("example", [row[1] for row in self.query(backup, "PRAGMA table_info(main_insurancecompany)")])
        for path in self.documents.rglob("*"):
            if path.is_file():
                self.assertEqual((backup / path.relative_to(self.repo)).read_bytes(), path.read_bytes())
        sql = "SELECT short_name, example FROM main_insurancecompany"
        self.assertEqual(self.query(self.repo, sql), [("New master edit", 42)])
        self.assertEqual(self.query(self.task, sql), [("Experiment", 42)])
        self.command(".venv/bin/python", "tools/dev_data.py", "migrate")
        self.assertEqual(list(self.repo.glob("prechange-*")), [backup])
        newer = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {backup, newer})
        newest = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {newer, newest})

    def test_rehearsal_blocks_record_loss_and_retains_the_original_backup(self):
        self.add_migration(self.repo, 'migrations.RunSQL("DELETE FROM main_insurancecompanyname")')
        output = self.command(".venv/bin/python", "tools/dev_data.py", "migrate", success=False)
        self.assertIn("Existing records missing", output)
        backup, = self.repo.glob("prechange-*")
        for folder in (backup, self.repo):
            self.assertEqual(self.query(folder, "SELECT COUNT(*) FROM main_insurancecompanyname"), [(1,)])
            self.assertFalse(self.query(folder, "SELECT id FROM django_migrations WHERE name='9999_example'"))
        self.assertFalse(list(self.repo.glob(".dms-backup-*")))
        self.manual_backup()
        newer = self.manual_backup()
        newest = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {backup, newer, newest})

    def test_failed_live_migration_is_protected_after_a_successful_retry(self):
        self.add_migration(self.repo, 'migrations.RunPython(fail_live)')
        path = self.repo / "main/migrations/9999_example.py"
        path.write_text('''from pathlib import Path
from django.conf import settings

def fail_live(apps, schema_editor):
    root = Path(settings.BASE_DIR)
    if Path(schema_editor.connection.settings_dict["NAME"]).parent == root and not (root / "retry").exists():
        raise RuntimeError("Live migration failed")

''' + path.read_text())
        first = self.manual_backup()
        second = self.manual_backup()
        output = self.command(".venv/bin/python", "tools/dev_data.py", "migrate", success=False)
        self.assertIn("Rehearsal passed", output)
        self.assertIn("Live migration failed", output)
        recovery, = set(self.repo.glob("prechange-*")) - {first, second}
        self.assertTrue(first.exists())
        (self.repo / "retry").touch()
        self.command(".venv/bin/python", "tools/dev_data.py", "migrate")
        successful, = set(self.repo.glob("prechange-*")) - {second, recovery}
        self.assertFalse(first.exists())
        newer = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {recovery, successful, newer})
        newest = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {recovery, newer, newest})
        self.assertFalse(self.query(recovery, "SELECT id FROM django_migrations WHERE name='9999_example'"))

    def test_interruption_before_confirmation_keeps_the_recovery_pair(self):
        self.add_migration(self.repo, 'migrations.RunSQL("SELECT 1")')
        with tempfile.TemporaryDirectory(prefix=".dms-backup-", dir=self.repo) as work:
            pending = Path(work) / "pending"
            self.command(".venv/bin/python", "tools/dev_data.py", "migrate", "--pending", pending)
            self.assertTrue(pending.is_file())
            recovery, = self.repo.glob("prechange-*")
            # Stop here without confirming the final master checks.
        newer = self.manual_backup()
        newest = self.manual_backup()
        self.assertEqual(set(self.repo.glob("prechange-*")), {recovery, newer, newest})

    def test_edits_during_rehearsal_stop_the_live_migration(self):
        # Simulate another writer in this temporary checkout while the rehearsal runs.
        self.add_migration(self.repo, 'migrations.RunPython(other_writer)')
        path = self.repo / "main/migrations/9999_example.py"
        path.write_text('''import sqlite3
from pathlib import Path
from django.conf import settings

def other_writer(apps, schema_editor):
    with sqlite3.connect(Path(settings.BASE_DIR) / "db.sqlite3") as other:
        other.execute("UPDATE main_insurancecompany SET short_name='Interrupted'")

''' + path.read_text())
        output = self.command(".venv/bin/python", "tools/dev_data.py", "migrate", success=False)
        self.assertIn("Local data changed during rehearsal", output)
        self.assertEqual(self.query(self.repo, "SELECT short_name FROM main_insurancecompany"), [("Interrupted",)])
        self.assertFalse(self.query(self.repo, "SELECT id FROM django_migrations WHERE name='9999_example'"))


if __name__ == "__main__":
    unittest.main()
