# Hostinger preflight

Use the established private connection for the DMS VPS. Verify the target
against the user's current infrastructure instructions and trusted host key.
Keep hostnames, private addresses, credentials, provider data and raw logs
out of Git and reports. Never disable host verification or change SSH access.

## Routine releases from the MacBook Pro

Use the Mac's **dms-hostinger** OpenSSH profile over Tailscale. It selects
a dedicated key unlocked by macOS Keychain and requires the trusted server
key. This is a restricted command interface. Use the system SSH client.
Check `tailscale status` and `ssh -G dms-hostinger` locally. Require the
expected private peer, dedicated identity, identities-only mode, strict
host key checking and batch mode. Keep actual addresses and key material
outside the repository.

1. Run `ssh -T dms-hostinger status`. Check the checkout, service metadata,
   listeners, worker count and restart counts against the expectations below.
   Record the printed HEAD and PIDs as data. Never evaluate SSH output as shell code.
2. Run `ssh -T dms-hostinger preflight` after the code review. Check free space,
   service settings, permissions, dependencies, GitHub read access, migration
   history and plan, and private page and asset results. Require a zero exit
   and the same baseline. Review the candidate separately for database impact.
3. Follow the [release steps](../SKILL.md#3-publish-the-tested-commit) for the
   reservation, publication and final status check. Only the exact
   `deploy BEFORE_SHA TESTED_SHA APP_PID NGINX_PID` command can start a release.
   It checks the recorded baseline and runs the existing pinned deployment.
4. Run `ssh -T dms-hostinger verify` and [verify the result](#verify-the-result).
   Compare with the original baseline and check any changed behavior separately.

If SSH fails, stop and identify whether the private route, server identity,
key, command or a DMS check failed. Never retry a disconnected deployment
blindly. Do not try alternate keys, public SSH or weakened security options.
Use the Hostinger web console for recovery, deeper diagnostics, a separately
requested restart, or approved database work. Reverify the target and apply
the same release gates there. The commands below describe the equivalent
checks inside the console. Do not send shell scripts through the SSH profile.

## Locate the service and checkout

On the VPS inspect the identity and installed systemd configuration locally.

```sh
hostname
id
systemctl show dms -p LoadState -p ActiveState -p SubState -p MainPID -p NRestarts \
  -p User -p WorkingDirectory -p BindReadOnlyPaths -p EnvironmentFiles -p ExecStart
systemctl show dms-nginx -p LoadState -p ActiveState -p MainPID -p ExecStart
ss -ltnp 'sport = :18010 or sport = :8010'
```

Compare with [dms.service](../../../../ops/dms.service),
[dms-nginx.service](../../../../ops/dms-nginx.service) and the
[private site](../../../../ops/nginx.conf.template). Gunicorn runs as
`dms` on loopback port 18010. The dedicated Nginx listens on the VPS
Tailscale IPv4 address on port 8010. Match listeners to their owners.
Inspect the installed unit's `BindReadOnlyPaths` source for the **real
checkout** and enter it. `/opt/dms` is the mount inside the service.

Require clean `master`, expected `github` remote for `dieg0andres/dms`,
the expected virtual environment and a nonempty existing database.

```sh
pwd -P
git status --short --branch --untracked-files=all
git rev-parse HEAD
test -x .venv/bin/python && test -f /etc/dms.env && test -s /var/lib/dms/db.sqlite3
```

Use the existing deployment identity. Deployment needs GitHub read access,
checkout and virtual environment write access, permission to run the
[management wrapper](../../../../ops/manage) using systemd-run and control
of `dms`. A restart needs no GitHub write access. Use only established
privileges for each command. If access is denied, identify the exact blocked
operation. Never grant blanket sudo, change ownership recursively or loosen
directory permissions to get past it.

## Check the production settings and baseline

Use `./ops/manage` for Django on the VPS. It runs as the service user with
the service's mount and environment file. Do not source or print that file.
Before migration queries, and again after staging code for database work,
confirm the effective paths, production mode and service account.

```sh
./ops/manage shell -v 0 -c '
from pathlib import Path
from django.conf import settings
import os, pwd
db = settings.DATABASES["default"]
path = Path("/var/lib/dms/db.sqlite3")
if (pwd.getpwuid(os.geteuid()).pw_name != "dms" or settings.DEBUG
    or db["ENGINE"] != "django.db.backends.sqlite3"
    or Path(db["NAME"]) != path or path.resolve(strict=True) != path
    or not path.is_file() or not path.stat().st_size or not os.access(path, os.R_OK | os.W_OK)
    or Path(settings.STATIC_ROOT).resolve(strict=True) != Path("/var/www/dms")):
    raise SystemExit("Unexpected DMS production settings or access")
print("DMS service settings verified")'
```

For deployment also confirm space, database directory and static-root write
access as `dms`. Run `./ops/verify-webapp` before changing a healthy release.
Diagnose failed baselines before deployment. For an outage recovery, a stopped
app or missing app listener can be expected. Resolve unexpected owners,
inconsistent checkouts or an interrupted migration first.

## Verify the result

Require [./ops/verify-webapp](../../../../ops/verify-webapp) to succeed.
It checks the production page markers and byte-for-byte home CSS through
private Nginx, a stable Gunicorn PID and a child process. A deployment already
runs it. Confirm the expected master PID change after a restart, both
configured workers, active service and no restart loop.

```sh
systemctl show dms -p ActiveState -p SubState -p MainPID -p NRestarts
ps --ppid "$(systemctl show dms -p MainPID --value)" -o pid,comm
systemctl is-active dms-nginx
```

Check new or changed app assets even in existing directories, plus a
representative file in each new package directory. Use bounded GETs through
the same private endpoint. Require HTTP 200, the expected content type and
bytes matching the collected file in `/var/www/dms`. Investigate a 403
using the installed Nginx identity and path permissions. Keep other sites,
listeners and system Nginx unchanged. For failures inspect
`journalctl -u dms -u dms-nginx -n 50 --no-pager` locally. Distinguish
service health, private HTTP results and any independently tested client access.
