from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import render
from django.templatetags.static import static
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST, require_safe

from . import scanner
from .case_views import require_access
from .certified_mail import add_numbers, available_labels
from .models import CertifiedMail


def check_access(request):
    # Only the separate, identity-checked development URLconf sets this attribute.
    if not getattr(request, "scanner_preview", False):
        return require_access(request, "change")


@never_cache
@require_safe
def scan(request):
    if denied := check_access(request):
        return denied
    return render(request, "main/scan.html", {
        "preview": getattr(request, "scanner_preview", False),
        "available": available_labels().count(),
        "configured": bool(scanner.project_key()),
        "max_images": scanner.MAX_IMAGES, "max_bytes": scanner.MAX_BYTES,
    })


@never_cache
@sensitive_post_parameters()
@sensitive_variables()
@require_POST
def extract(request):
    if denied := check_access(request):
        return denied
    if len(request.FILES.getlist("photo")) != 1 or len(request.FILES) != 1:
        return JsonResponse({"error": "Send one photo at a time."}, status=400)
    try:
        photo, preview = scanner.prepare_photo(request.FILES["photo"])
        rows = scanner.read_photo(photo)
    except scanner.ScanError as exc:
        return JsonResponse({"error": str(exc)}, status=422)
    existing = CertifiedMail.objects.filter(number__in=[r["number"] for r in rows])
    return JsonResponse({
        "labels": rows, "preview": preview,
        "existing": list(existing.values_list("number", flat=True)),
    })


@never_cache
@sensitive_post_parameters()
@require_POST
def save(request):
    if denied := check_access(request):
        return denied
    numbers = request.POST.getlist("number")
    if (not 1 <= len(numbers) <= scanner.MAX_IMAGES * scanner.MAX_LABELS
            or not all(map(scanner.valid_label, numbers))):
        return JsonResponse({"error": "Check the digits before adding these labels."}, status=400)
    # Re-check inventory at confirmation, including labels added since extraction.
    with transaction.atomic():
        added, rejected = add_numbers("\n".join(numbers))
    return JsonResponse({"added": added, "skipped": len(rejected), "available": available_labels().count()})


@require_safe
def manifest(request):
    url = reverse("mail_scan")
    return JsonResponse({
        "name": "DMS Certified Mail", "short_name": "Mail Scan", "id": url,
        "start_url": url, "scope": url, "display": "standalone",
        "background_color": "#f5f8f8", "theme_color": "#08786b",
        "icons": [{"src": static(f"main/scan-{size}.png"), "sizes": f"{size}x{size}",
                   "type": "image/png"} for size in (192, 512)],
    }, content_type="application/manifest+json")
