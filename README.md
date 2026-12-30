# DMS

The Demand Management System uses Python 3.12, Django 5.2 and a separate
SQLite database per environment.

## Directories

The dashboard at `/` links to medical service providers, insurance companies
and Django admin at `/admin/`. Both directories allow anyone who can reach
them to add, edit and delete entries without signing in. Use test data
while access is open.

### Medical service providers

At `/medical-service-providers`, contact name, phone and email are optional
and searchable. The directory shows only the last four digits of a saved tax ID.
Leave the tax ID blank on edit to keep it. The database stores all nine
digits, including leading zeros. Separate offices can share a tax ID.

### Insurance companies

At `/insurance-companies`, enter an address, a contact name and at least
one company name. The phone number is optional. Use **Add another name**
for each additional name that shares those details. Choose **Primary**
beside the name to display in the directory. Search by any name, address,
contact or phone. Each matching company appears once under its primary name.

Each `InsuranceCompanyName` has its own ID, which stays the same when its
spelling changes. Use `company.names.get(pk=selected_id).name` for one
name and `company.names.values_list("name", flat=True)` for all names.
Migration 0004 makes each existing company's first name its initial primary.
The choice of which names appear on a demand letter belongs to the future
case workflow.

### Django admin

On the local development server you can manage both directories and
inspect Users, Groups and Permissions without an account. Lists mask tax
IDs. The provider edit form shows the full number. Edit insurance company
names on the company form. **Insurance companies** shows one record per
company with its shared contact information. **Insurance company names**
is a read-only index of the related table with one row per name.
Anonymous changes update timestamps but have no user history in Django
admin. Outside local development, admin requires a staff login and the
corresponding view, add, change and delete permissions. Grant permissions
for both insurance companies and their names to manage both.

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
