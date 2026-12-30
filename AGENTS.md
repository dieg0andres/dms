# DMS

## Parallel development

- Develop and test on the Mac. Keep the main checkout on `master` for review,
  integration and releases. Handle Git for the user. Each agent owns one
  task worktree. Run `./tools/task` in main to see existing work, then
  `./tools/task short-name` for a unique `codex/short-name` branch based on
  committed local master. Resume only your own existing task.
- Enter `.worktrees/short-name` and verify the branch and status. Edit, test
  and commit only your task's files there. Activate `.venv` and unset
  `SQLITE_PATH` in each checkout. The task has its own migrated SQLite database.
  Use synthetic fixtures. Treat the shared venv as read-only and isolate
  dependency changes. Use a free loopback port for `./tools/dev` and leave
  other agents' previews alone.
- Register new application models with appropriate permissions in Django admin.
  Coordinate changes to shared models and migrations early. Run `./tools/check`
  locally. Hand off the branch, full commit hash, tests, database impact,
  outstanding work and any preview or files to keep. Leave the task available
  for review until integration is complete.

## Local integration

- Use [integrate-dms](.agents/skills/integrate-dms/SKILL.md) for handoff review,
  conflict resolution, local merges and cleanup. One integrator at a time
  coordinates merges and releases via `./tools/integrate`. Other agents may
  continue work inside their own worktrees.
- Review the selected task, check divergence from `github/master` and check
  Git conflicts and the combined Django migration graph before merging.
  Merge only the reviewed task. Run `./tools/check` on the merged commit
  and record the passing hash. Preserve other agents' work and needed ignored
  data. Retire only confirmed finished worktrees and their merged branches.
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
