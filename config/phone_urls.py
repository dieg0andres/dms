"""Keep other DMS routes, especially admin and case data, off the phone proxy."""
from django.conf import settings
from django.contrib.staticfiles.views import serve
from django.http import HttpResponseForbidden, JsonResponse
from django.urls import re_path

from main.scan_urls import urlpatterns as scanner_urls
from main.scanner import MAX_BYTES


def serve_identity(get_response):
    def middleware(request):
        # Tailscale Serve strips untrusted identity headers and sets its own.
        # Only trust these on the dedicated loopback listener, never a LAN IP.
        login = request.headers.get("Tailscale-User-Login")
        if (request.META.get("REMOTE_ADDR") != "127.0.0.1"
                or not login or login != settings.PHONE_LOGIN):
            return HttpResponseForbidden("Use the same Tailscale account as the development Mac.")
        request.get_host()  # Enforce ALLOWED_HOSTS before serving anything.
        if request.method == "POST":
            # Bound the multipart body before CSRF triggers Django's upload handlers.
            length = request.headers.get("Content-Length", "")
            if not length.isdecimal() or len(length) > 9 or int(length) > MAX_BYTES + 65536:
                return JsonResponse({"error": "Choose a photo up to 16 MB."}, status=413)
        request.META["wsgi.url_scheme"] = "https"
        request.scanner_preview = True
        return get_response(request)
    return middleware


urlpatterns = [
    *scanner_urls,
    re_path(r"^static/(?P<path>main/(?:(?:home|site|scan)\.css|scan\.js|mark\.svg|scan-(?:192|512)\.png))$",
            serve, {"insecure": True}),
]
