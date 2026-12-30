# DMS

- Develop and test on the Mac. Keep the main checkout on `master`. Use
  `./tools/task` to list work and `./tools/task short-name` to create an
  isolated `codex/short-name` branch. Activate `.venv` and unset `SQLITE_PATH`
  in each worktree. Use a free loopback port and treat the shared venv as read-only.
- Register new application models with appropriate permissions in Django admin.
  Run `./tools/check` locally and on the merged commit. Check for conflicts
  and divergence from `github/master` before merging. Never force-push.
- Only publish, deploy or restart on request. Follow the README. Verify the
  target host and checkout first. Never edit app code directly on the VPS.
  Keep the database, credentials, machine names and private addresses out of Git.
- Check for database impact. For changes to an existing production database,
  review the plan, obtain approval and take a verified SQLite backup first.
- systemd owns Gunicorn and the private Nginx instance. Keep other sites and
  ports unchanged. Verify the page and CSS after every release. Update the
  verification markers alongside intentional changes to the home page.
