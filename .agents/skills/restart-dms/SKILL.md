---
name: restart-dms
description: Start or restart the existing DMS Gunicorn service on the Hostinger VPS and verify private Nginx, page and CSS health. Use for requested DMS application restarts or recovery without deploying code.
---

# Restart the existing DMS application

Require an explicit start or restart request. A review or status question
authorizes no restart. For new code follow [deploy-dms](../deploy-dms/SKILL.md).
Leave Git, dependencies, database contents, static files, Nginx, other sites
and the OS untouched. Never run the deployment script for a restart.

1. Follow the [Hostinger preflight](../deploy-dms/references/hostinger.md).
   Record the existing SHA and PID. Check for concurrent maintenance or an
   interrupted deployment. A stopped unit may have no Gunicorn listener.
   Verify the installed service and checkout even during an outage. The web
   verifier prints the on-disk HEAD. Compare available release records,
   `systemctl show dms -p ExecMainStartTimestamp` and `git reflog -1 --date=iso`
   to detect a checkout updated since the running process started.
2. Run `./ops/manage check` and `./ops/manage migrate --check`. If a check
   fails, stop. Diagnose with the error, `./ops/manage showmigrations --list`
   and `./ops/manage migrate --plan` when safe. An exit code alone cannot
   diagnose pending migrations. Resolve any release mismatch before proceeding.
   Never migrate, pull, install, launch a competing Gunicorn, kill an unrelated
   listener or reboot the VPS.
3. Reconfirm HEAD, PID and scope before acting. For an authorized restart
   run `systemctl restart dms.service` once.
   For a start-only request use `systemctl start dms.service` only if
   inactive. If already running, verify it without cycling it.
4. Run [./ops/verify-webapp](../../../ops/verify-webapp) immediately and
   [verify the result](../deploy-dms/references/hostinger.md#verify-the-result).
   Compare the PID before and after a restart and confirm HEAD is unchanged.
   If SSH drops or checks fail, inspect the current state and relevant
   journal before considering any retry.

Report the action, unchanged release, service and worker state, private
page and CSS checks, and any unresolved issue. A failed Nginx check alone
does not authorize a proxy restart.
