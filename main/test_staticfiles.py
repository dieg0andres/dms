"""Exercise real production asset collection without touching the deployed static root."""

import os
import tempfile
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.templatetags.static import static
from django.test import TestCase

from ops.verify_web import verify


class ProductionStaticTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        with patch.dict(os.environ, DJANGO_DEBUG="False"):
            production = run_path(str(settings.BASE_DIR / "config/settings.py"))
        self.enterContext(self.settings(DEBUG=False, STORAGES=production["STORAGES"], STATIC_ROOT=self.root))
        self.collect()

    def collect(self):
        call_command("collectstatic", interactive=False, verbosity=0)

    def fetch(self, path, mime):
        if path.startswith("/static/"):
            return (self.root / path.removeprefix("/static/")).read_bytes()
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.headers["Content-Type"].split(";")[0], mime)
        return page.content

    def test_versioned_pages_and_release_checks(self):
        verify(self.fetch, self.root)
        home = static("main/home.css")
        self.assertNotEqual(home, "/static/main/home.css")
        for route in ("/", "/insurance-companies"):
            page = self.client.get(route)
            self.assertIn("no-store", page.headers["Cache-Control"])
            self.assertContains(page, f'href="{home}"')

        def stale_link(path, mime):
            data = self.fetch(path, mime)
            return data.replace(home.encode(), b"/static/main/home.css") if path == "/" else data

        with self.assertRaisesRegex(ValueError, "does not reference"):
            verify(stale_link, self.root)
        with self.assertRaisesRegex(ValueError, "Incorrect bytes"):
            verify(lambda path, mime: b"old" if path == home else self.fetch(path, mime), self.root)

        self.client.force_login(get_user_model().objects.create_superuser(username="test-admin"))
        for route, assets in [
            ("/cases/add/", ("cases.css", "cases.js")),
            ("/certified-mail/scan", ("scan.css", "scan.js")),
        ]:
            page = self.client.get(route)
            for asset in assets:
                self.assertContains(page, f'"{static("main/" + asset)}"')
            self.assertNotContains(page, "?v=")

    def test_only_changed_assets_get_new_urls_across_deploys(self):
        home, tables = static("main/home.css"), static("main/tables.js")
        original = self.fetch(home, "text/css")
        with tempfile.TemporaryDirectory() as folder:
            changed = Path(folder) / "main/home.css"
            changed.parent.mkdir()
            changed.write_bytes(original + b"\n/* next release */\n")
            # A previous manifest and its files can agree with each other but still be stale.
            with self.assertRaisesRegex(ValueError, "Stale version"):
                verify(self.fetch, self.root, source=Path(folder))
            with self.settings(STATICFILES_DIRS=[folder]):
                self.collect()
                updated = static("main/home.css")
                self.assertNotEqual(home, updated)
                self.assertEqual(tables, static("main/tables.js"))
                self.assertEqual(self.fetch(updated, "text/css"), changed.read_bytes())
                self.assertEqual(self.fetch(home, "text/css"), original)
                self.assertContains(self.client.get("/"), f'href="{updated}"')
