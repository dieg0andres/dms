# DMS

The Demand Management System uses Python 3.12, Django 5.2 and a separate
SQLite database per environment.

## Medical service providers

The dashboard placeholder at `/` links to the provider directory at
`/medical-service-providers` and Django admin at `/admin/`. Contact name,
phone and email are optional and searchable in both interfaces.

Anyone who can reach the directory can add, edit and delete providers
without signing in. Use test data while access is open. The directory
shows only the last four digits of a saved tax ID.
Leave the tax ID blank on edit to keep it. The database stores all nine
digits, including leading zeros. Separate offices can share a tax ID.

The Django admin dashboard shows Medical service providers, Users, Groups
and Permissions. On the local development server you can manage providers
and inspect permission settings without an account. Lists mask tax IDs.
The admin edit form shows the full number.
Anonymous changes update timestamps but have no user history in Django
admin. Outside local development, admin requires a staff login and the
corresponding view, add, change and delete permissions.

## Develop

Run `./tools/dev` and visit http://127.0.0.1:8010/.
For a new checkout, first run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(umask 077; set -C; python -c 'import secrets; print("DJANGO_DEBUG=True\nDJANGO_SECRET_KEY=" + secrets.token_hex(32))' > .env)
python manage.py migrate
```

Templates live in `main/templates/main/` and `templates/admin/`. Both use
styles from `main/static/main/`.
Run `./tools/check` before release. For parallel work, `./tools/task greeting`
creates a worktree with its own database. Run `./tools/dev 8011` there.

## Release

Use [deploy-dms](.agents/skills/deploy-dms/SKILL.md) for the full release
procedure. For a production release, compare the entire change since the VPS
commit with its migration history before publishing. Migrations and one-time
data changes need separate approval. For a GitHub-only push, stop after
verifying the remote hash.

From the clean Mac checkout on `master`, verify the remote `github` and run

```sh
./tools/check && git rev-parse HEAD && git push github master && git ls-remote github refs/heads/master
```

Require both hashes to match. For approved database work, first follow the
[staging, backup and migration procedure](.agents/skills/deploy-dms/references/database.md).
From the configured server checkout, run `./ops/deploy FULL_COMMIT_SHA`
with the tested hash. This fetches and fast-forwards to that exact commit,
checks migrations, collects static assets, restarts Gunicorn and checks the
page and CSS through Nginx. It checks pending migrations **after** updating
code and dependencies. It cannot detect a separate data import. Review
changes to systemd and Nginx separately. Keep private settings and databases
off Git.

For a restart of the installed app, use
[restart-dms](.agents/skills/restart-dms/SKILL.md). This leaves the checkout,
database, static files and private Nginx in place.

## Server maintenance

The service account sees the checkout read-only at `/opt/dms` inside systemd.
Use `./ops/manage` for management commands. Settings live in `/etc/dms.env`,
SQLite in `/var/lib/dms/db.sqlite3`, and collected assets in `/var/www/dms`.
The systemd unit uses the real checkout path in place of `@CHECKOUT@`.
Nginx uses the server's Tailscale IPv4 address in place of `@TAILSCALE_IP@`
in `/etc/dms-nginx.conf`. Only the private HTTP endpoint on port 8010 is
configured. Revisit HTTPS and authentication before adding sensitive data.

Ubuntu's Nginx binary is installed separately to avoid starting a default
website. During patching, refresh the Ubuntu package index, run
`./ops/install-nginx`, then `systemctl restart dms-nginx` and
`./ops/verify-webapp`. Ordinary application releases leave Nginx running.
