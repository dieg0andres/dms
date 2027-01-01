"""Verify the release through private Nginx, including the URLs sent to browsers."""

import hashlib
import http.client
import json
import sys
from pathlib import Path

TYPES = {
    ".css": "text/css", ".js": "application/javascript", ".svg": "image/svg+xml",
    ".png": "image/png", ".woff2": "font/woff2",
}
SOURCE = Path(__file__).resolve().parents[1] / "main" / "static"


def get(host, path, content_type):
    conn = http.client.HTTPConnection(host, 8010, timeout=4)
    try:
        conn.request("GET", path)
        response = conn.getresponse()
        if response.status != 200 or response.headers.get_content_type() != content_type:
            raise ValueError(f"Unexpected status or content type for {path}: {response.status}")
        return response.read()
    finally:
        conn.close()


def verify(fetch, root, source=SOURCE):
    paths = json.loads((root / "staticfiles.json").read_text())["paths"]
    urls = {}
    # The original files can be correct even when the browser's hashed URLs fail.
    names = [p.relative_to(source) for p in (source / "main").rglob("*") if p.is_file() and p.suffix in TYPES]
    for name in [*names, Path("admin/css/base.css"), Path("admin/css/login.css")]:
        stored = Path(paths[str(name)])
        if stored.parent != name.parent or stored.suffix != name.suffix:
            raise ValueError(f"Invalid manifest path for {name}")
        # Django hashes the final bytes, including rewritten links in CSS.
        data = (root / stored).read_bytes()
        # Unlike admin CSS, DMS assets are self-contained. Detect a valid but stale manifest.
        if name.parts[0] == "main" and data != (source / name).read_bytes():
            raise ValueError(f"Stale version for {name}")
        digest = hashlib.md5(data, usedforsecurity=False).hexdigest()[:12]
        if stored != name.with_suffix(f".{digest}{name.suffix}"):
            raise ValueError(f"Incorrect version for {name}")
        url = f"/static/{stored}"
        if fetch(url, TYPES[name.suffix]) != data:
            raise ValueError(f"Incorrect bytes for {url}")
        urls[str(name)] = url

    def page(route, *assets):
        html = fetch(route, "text/html").decode()
        for asset in assets:
            url = urls[asset]
            if f'href="{url}"' not in html and f'src="{url}"' not in html:
                raise ValueError(f"{route} does not reference {url}")
        return html

    directories = {
        "/lawyers": "Lawyers",
        "/medical-service-providers": "Medical service providers",
        "/insurance-companies": "Insurance companies",
    }
    for route, title in {"/": "Dashboard", **directories}.items():
        assets = ["main/site.css", "main/home.css", "main/mark.svg"]
        if route == "/":
            assets.append("main/lifecycle.css")
        if route in ("/medical-service-providers", "/insurance-companies"):
            assets.extend(["main/tables.css", "main/tables.js"])
        html = page(route, *assets)
        if f"<h1>{title}</h1>" not in html or ">Production<" not in html:
            raise ValueError(f"Missing production page markers on {route}")
        if route == "/":
            links = ["/cases", "/document-templates/", "/case-closure-reasons", "/certified-mail", *directories]
            if ("dashboard-panel" not in html or "Cases" not in html or "Certified Mail" not in html
                    or html.count('class="directory-count"') != 3
                    or any(f'href="{link}"' not in html for link in links)):
                raise ValueError("Missing dashboard links or counts")
            if 'class="worklist-count"' in html or 'class="case-count"' in html:
                raise ValueError("Unauthenticated dashboard exposed case counts")
    page("/admin/login/", "main/admin.css", "admin/css/base.css", "admin/css/login.css")
    page("/document-templates/", "main/cases.css", "main/demands.css")
    manifest = json.loads(fetch("/certified-mail/scan/manifest.webmanifest", "application/manifest+json"))
    if [icon["src"] for icon in manifest["icons"]] != [urls["main/scan-192.png"], urls["main/scan-512.png"]]:
        raise ValueError("Incorrect scanner icon URLs")


if __name__ == "__main__":
    try:
        verify(lambda path, mime: get(sys.argv[1], path, mime), Path("/var/www/dms"))
    except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
        sys.exit(f"Web check failed: {error}")
