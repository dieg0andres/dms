# DMS

## Persistent development data

- The Mac's main checkout owns the reusable **synthetic** records in
  `db.sqlite3` and the matching `case-documents/` tree (uploads, Word
  templates and generated letters). Keep both private, together and out
  of Git. Never reset, replace or seed master for a test. Never use VPS data.
- Start each task with `./tools/task short-name` in main. This takes a
  verified, independent copy of both parts and creates fresh task settings.
  Use `./tools/task --empty short-name` only for an intentional clean start.
  If copying fails, investigate the failure. Never silently fall back to empty.
- Make experimental changes only inside your task. The copy is taken once.
  Neither later edits nor Git merges synchronize records or files. Save
  reusable examples through the main preview when requested. Any transfer
  from a task needs a separate, reviewed import. Never copy a task over master.

## Parallel development

- Develop and test on the Mac. Keep the main checkout on `master` for review,
  integration and releases. Handle Git for the user. Each agent owns one
  task worktree. Run `./tools/task` in main to see existing work before
  creating a unique `codex/short-name` branch from committed local master.
  Resume only your own existing task.
- Enter `.worktrees/short-name` and verify the branch and status. Edit, test
  and commit only your task's files there. Activate `.venv` and unset
  `SQLITE_PATH` in each checkout. Verify the local paths before migrating.
  Use synthetic fixtures and temporary storage in tests. Treat the shared
  venv as read-only and isolate dependency changes. Use a free loopback
  port for `./tools/dev` and leave other agents' previews alone.
- Register new application models with appropriate permissions in Django admin.
  Coordinate changes to shared models and migrations early. Commit migration
  files with the code. Exercise changes on existing rows and a fresh install.
  Keep migrations repeatable on independent copies, with no external side
  effects. Run `./tools/check` locally.
  Hand off the branch, full commit hash, tests, database impact,
  outstanding work and any preview or files to keep. Leave the task available
  for review until integration is complete.

## Local integration

- Use [integrate-dms](.agents/skills/integrate-dms/SKILL.md) for handoff review,
  conflict resolution, local merges and cleanup. One integrator at a time
  coordinates merges and releases via `./tools/integrate`. Other agents may
  continue work inside their own worktrees.
- Review the selected task, check divergence from `github/master` and check
  Git conflicts and the combined Django migration graph before merging.
  Merge only the reviewed task. Keep edits to master paused during migration.
  `./tools/integrate merge` checks the current data, backs up both parts
  when migrations are pending, rehearses on a copy, then migrates and
  verifies master in place. Never bypass this with a raw migrate on an
  existing master. Preserve the backup and stop on failure.
- Run `./tools/check` on the merged commit and record the passing hash.
  Preserve other agents' work and needed ignored data. Retire only
  confirmed finished worktrees and their merged branches.
  Never force cleanup or force-push.

## Production

- Only publish, deploy or restart on request. Follow the [README](README.md).
  Verify the target host and checkout first. Never edit app code on the VPS.
  Keep the database, credentials, machine names and private addresses out of Git.
- systemd owns Gunicorn and the private Nginx instance. Keep other sites and
  ports unchanged. Verify the page and CSS after every release. Update the
  verification markers alongside intentional changes to the home page.
- Use [deploy-dms](.agents/skills/deploy-dms/SKILL.md) for a release review,
  GitHub publication or deployment to Hostinger. A GitHub-only request ends
  with verification of the published commit.
- Assess database impact from the entire VPS-to-release diff and production
  migration history. If no work is needed, proceed without a database question.
  Investigate unresolved checks before continuing.
- A deployment request alone does not authorize migrations or one-time data
  changes. Review the plan, obtain explicit approval for that scope and take a
  [verified SQLite backup](.agents/skills/deploy-dms/references/database.md)
  immediately before the change. Honor existing approval for the same work.
- Use [restart-dms](.agents/skills/restart-dms/SKILL.md) for a requested
  start or restart of the existing application. Leave code and data alone.
