from django.urls import path

from . import scan_views

urlpatterns = [
    path("certified-mail/scan", scan_views.scan, name="mail_scan"),
    path("certified-mail/scan/read", scan_views.extract, name="mail_scan_read"),
    path("certified-mail/scan/save", scan_views.save, name="mail_scan_save"),
    path("certified-mail/scan/manifest.webmanifest", scan_views.manifest, name="mail_scan_manifest"),
]
