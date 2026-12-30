# DMS

- Develop and test on the Mac. Keep the main checkout on `master`. Use
  `./tools/task` to list work and `./tools/task short-name` to create an
  isolated `codex/short-name` branch. Activate `.venv` and unset `SQLITE_PATH`
  in each worktree. Use a free loopback port and treat the shared venv as read-only.
- Register new application models with appropriate permissions in Django admin.
  Run `./tools/check` locally and on the merged commit. Check for conflicts
  and divergence from `github/master` before merging. Never force-push.
- Only publish, deploy or restart on request. Follow the [README](README.md).
  Verify the target host and checkout first. Never edit app code on the VPS.
  Keep the database, credentials, machine names and private addresses out of Git.
- systemd owns Gunicorn and the private Nginx instance. Keep other sites and
  ports unchanged. Verify the page and CSS after every release. Update the
  verification markers alongside intentional changes to the home page.

## Production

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
