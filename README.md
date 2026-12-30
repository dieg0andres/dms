# DMS

Demand Management System starts with a Django template, a single stylesheet
and a SQLite database per environment. Python 3.12 and Django 5.2.

## Develop

Run `./tools/dev` and visit http://127.0.0.1:8010/. For a new checkout, first run

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
(umask 077; set -C; python -c 'import secrets; print("DJANGO_DEBUG=True\nDJANGO_SECRET_KEY=" + secrets.token_hex(32))' > .env)
python manage.py migrate
```

Edit `main/templates/main/home.html` and `main/static/main/home.css`.
Run `./tools/check` before release. For parallel work, `./tools/task greeting`
creates a worktree with its own database. Run `./tools/dev 8011` there.

## Release

The main checkout uses `master` and the remote `github`. With a clean, tested
commit on the Mac, run

```sh
./tools/check && git push github master && git rev-parse HEAD
```

From the configured server checkout, run `./ops/deploy FULL_COMMIT_SHA`
with the printed hash. This fetches and fast-forwards to that exact commit,
checks migrations, collects static assets, restarts Gunicorn and checks the
page and CSS through Nginx. It stops for pending migrations. Review changes
to systemd and Nginx separately. Keep private settings and databases off Git.
