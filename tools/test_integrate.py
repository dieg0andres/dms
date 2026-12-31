"""Behavioral integration checks with disposable Git worktrees and a file-only remote."""

import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

TOOL = Path(__file__).resolve().with_name("integrate")


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "main"
        self.repo.mkdir()
        self.task = self.repo / ".worktrees" / "sample"
        self.remote = self.root / "remote.git"
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        self.env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                        GIT_ALLOW_PROTOCOL="file", SQLITE_PATH="must not leak")
        self.git("init", "-b", "master")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.repo / ".gitignore").write_text(".worktrees/\n.local\n.main-check-fails\n.venv/\n.dms-backup-*/\n")
        check = self.repo / "tools" / "check"
        check.parent.mkdir()
        python = self.repo / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.symlink_to(sys.executable)
        check.with_name("dev_data.py").write_text("""import os, sys
assert "SQLITE_PATH" not in os.environ
with open(os.environ["TEST_LOG"], "a") as log:
    print(sys.argv[1], file=log)
if os.environ.get("FAIL_DATA") == sys.argv[1]:
    sys.exit(1)
if sys.argv[1] == "migrate" and os.environ.get("TEST_MIGRATION"):
    assert sys.argv[2] == "--pending"
    with open(sys.argv[3], "x") as pending:
        pending.write("ready")
if sys.argv[1] == "confirm-backup":
    with open(sys.argv[2]) as pending:
        assert pending.read() == "ready"
""")
        check.write_text("""#!/bin/sh
set -eu
test -z "${SQLITE_PATH:-}"
echo "$PWD" >> "$TEST_LOG"
test ! -f fail-check
test ! -f .main-check-fails
""")
        check.chmod(0o755)
        self.log = self.root / "checks"
        self.env["TEST_LOG"] = str(self.log)
        self.git("add", ".")
        self.git("commit", "-m", "base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("clone", "--bare", ".", str(self.remote))
        self.git("remote", "add", "github", str(self.remote))
        self.git("worktree", "add", "-b", "codex/sample", str(self.task))
        self.git("commit", "--allow-empty", "-m", "selected", cwd=self.task)
        self.tip = self.git("rev-parse", "HEAD", cwd=self.task)

    def git(self, *args, cwd=None):
        return subprocess.check_output(
            ["git", *args], cwd=cwd or self.repo, env=self.env,
            text=True, stderr=subprocess.STDOUT,
        ).strip()

    def tool(self, *args, success=True):
        result = subprocess.run(
            [sys.executable, str(TOOL), *args], cwd=self.repo, env=self.env,
            text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        if success is not None:
            self.assertEqual(result.returncode == 0, success, result.stdout)
        return result

    def reserve(self, *args):
        return self.tool(*args).stdout.split()[-1]

    def test_verified_fast_forward_does_not_publish_or_remove_task(self):
        token = self.reserve("start", "sample")
        self.tool("merge", token)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task), "check", "migrate", str(self.repo)])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.remote), self.base)
        self.assertTrue(self.task.is_dir())
        self.tool("finish", token)

    def test_only_one_owner_even_in_parallel(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            results = list(pool.map(lambda _: self.tool("start-release", success=None), range(3)))
        winner, = [r for r in results if r.returncode == 0]
        token = winner.stdout.split()[-1]
        self.tool("start", "sample", success=False)
        self.tool("merge", token, success=False)
        self.tool("finish", "someone-else", success=False)
        self.assertNotIn(token, self.tool("status").stdout)
        self.tool("finish", token)
        self.tool("start", "sample")

    def test_dirty_or_moved_task_stops_integration(self):
        token = self.reserve("start", "sample")
        (self.task / "work").write_text("unfinished")
        self.tool("merge", token, success=False)
        self.git("add", "work", cwd=self.task)
        self.git("commit", "-m", "moved", cwd=self.task)
        self.tool("merge", token, success=False)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_non_fast_forward_task_requires_reconciliation(self):
        self.git("commit", "--allow-empty", "-m", "other work")
        current = self.git("rev-parse", "HEAD")
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.git("rev-parse", "HEAD"), current)
        self.assertFalse(self.log.exists())

    def test_new_remote_commit_blocks_local_merge(self):
        token = self.reserve("start", "sample")
        self.git("push", "github", f"{self.tip}:refs/heads/master")
        self.tool("merge", token, success=False)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_failed_task_checks_leave_master_intact(self):
        (self.task / "fail-check").touch()
        self.git("add", "fail-check", cwd=self.task)
        self.git("commit", "-m", "failing", cwd=self.task)
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task)])
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_ignored_main_file_is_preserved(self):
        (self.repo / ".local").write_text("keep")
        (self.task / ".local").write_text("incoming")
        self.git("add", "-f", ".local", cwd=self.task)
        self.git("commit", "-m", "track ignored path", cwd=self.task)
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task), "check"])
        self.assertEqual((self.repo / ".local").read_text(), "keep")
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_existing_data_problem_blocks_fast_forward(self):
        self.env["FAIL_DATA"] = "check"
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task), "check"])

    def test_failed_migration_stops_after_fast_forward_with_reservation(self):
        self.env["FAIL_DATA"] = "migrate"
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task), "check", "migrate"])
        self.tool("start-release", success=False)
        self.tool("finish", token)

    def test_failed_main_check_preserves_task_and_reservation(self):
        self.env["TEST_MIGRATION"] = "yes"
        (self.repo / ".main-check-fails").touch()
        token = self.reserve("start", "sample")
        self.tool("merge", token, success=False)
        self.assertEqual(self.log.read_text().splitlines(), [str(self.task), "check", "migrate", str(self.repo)])
        self.assertFalse(list(self.repo.glob(".dms-backup-*")))
        self.assertEqual(self.git("rev-parse", "HEAD"), self.tip)
        self.assertEqual(self.git("rev-parse", "HEAD", cwd=self.task), self.tip)
        self.tool("merge", token, success=False)
        self.tool("start-release", success=False)
        self.tool("finish", token)

    def test_migration_backup_confirmed_only_after_master_checks(self):
        self.env["TEST_MIGRATION"] = "yes"
        token = self.reserve("start", "sample")
        self.tool("merge", token)
        self.assertEqual(self.log.read_text().splitlines(),
                         [str(self.task), "check", "migrate", str(self.repo), "confirm-backup"])
        self.assertFalse(list(self.repo.glob(".dms-backup-*")))
        self.tool("finish", token)


if __name__ == "__main__":
    unittest.main()
