import base64
import json
from io import BytesIO
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from . import scanner
from .certified_mail import add_numbers, available_labels, change_mailing
from .models import CertifiedMail
from .test_demands import DemandFixtures

A = "0000000000000000000017"
B = "0000000000000000000024"
C = "0000000000000000000031"


def photo(fmt="JPEG"):
    buffer = BytesIO()
    metadata = Image.Exif()
    metadata[274] = 6
    metadata[270] = "private caption"
    Image.new("RGB", (48, 32), "white").save(buffer, fmt, exif=metadata)
    return SimpleUploadedFile("private." + fmt.lower(), buffer.getvalue())


def success(labels):
    return json.dumps({"status": "completed", "output": [
        {"type": "reasoning"}, {"type": "message", "content": [
            {"type": "output_text", "text": json.dumps({"labels": labels})},
        ]},
    ]}).encode()


def row(number, uncertain=False):
    return {"number": number, "uncertain": uncertain}


@override_settings(DEBUG=True, DMS_SCANNER_MODEL="gpt-6.1-terra")
class ScannerTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.page = reverse("mail_scan")
        self.read = reverse("mail_scan_read")
        self.save = reverse("mail_scan_save")
        self.key = self.enterContext(patch("main.scanner.project_key", return_value="test-secret"))
        self.conn = self.enterContext(patch("main.scanner.http.client.HTTPSConnection")).return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200

    def test_existing_inventory_and_duplicate_rows_are_preview_only(self):
        add_numbers(A)
        change_mailing(self.case.pk, "assign", str(self.insurer.pk), None)
        self.response.read.return_value = success([
            row(C), row(C), row(A), row(B[:4] + " " + B[4:]), row(B, True), row("12?"),
        ])
        result = self.client.post(self.read, {"photo": photo()}).json()
        self.assertEqual(result["labels"], [row(C), row(A), row(B), row(B, True), row("12?", True)])
        self.assertEqual(result["existing"], [A])
        self.assertEqual(CertifiedMail.objects.count(), 1)
        self.assertFalse(available_labels().exists())
        args, kwargs = self.conn.request.call_args
        self.assertEqual(args, ("POST", "/v1/responses"))
        payload = json.loads(kwargs["body"])
        self.assertFalse(payload["store"])
        self.assertEqual(payload["model"], "gpt-6.1-terra")
        self.assertTrue(payload["text"]["format"]["strict"])
        self.assertNotIn("test-secret", str(result))
        self.assertNotIn("private.jpeg", kwargs["body"])
        for url in (payload["input"][0]["content"][0]["image_url"], result["preview"]):
            self.assertTrue(url.startswith("data:image/jpeg;base64,"))
            image = Image.open(BytesIO(base64.b64decode(url.split(",")[1])))
            self.assertEqual(image.size, (32, 48))
            self.assertFalse(image.getexif())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_rescanning_a_lost_label_cannot_make_it_available(self):
        add_numbers(A)
        label = CertifiedMail.objects.get(number=A)
        self.client.post(reverse("certified_mail"), {"mark_lost": label.pk})
        self.response.read.return_value = success([row(A)])
        self.assertEqual(self.client.post(self.read, {"photo": photo()}).json()["existing"], [A])
        result = self.client.post(self.save, {"number": [A]})
        self.assertEqual(result.json(), {"added": 0, "skipped": 1, "available": 0})
        label.refresh_from_db()
        self.assertEqual(label.status, "Lost")

    def test_heic_decodes_by_content_and_model_can_be_changed_server_side(self):
        self.response.read.return_value = success([row(B)])
        with override_settings(DMS_SCANNER_MODEL="another-model"):
            result = self.client.post(self.read, {"photo": photo("HEIF"), "model": "browser-model"})
        self.assertEqual(result.json()["labels"], [row(B)])
        body = json.loads(self.conn.request.call_args.kwargs["body"])
        self.assertEqual(body["model"], "another-model")

    def test_confirmation_rechecks_races_keeps_first_seen_order_and_is_idempotent(self):
        add_numbers(A)
        change_mailing(self.case.pk, "assign", str(self.insurer.pk), None)
        data = {"number": [C, C, A, B]}
        result = self.client.post(self.save, data)
        self.assertEqual(result.json(), {"added": 2, "skipped": 2, "available": 2})
        self.assertEqual(self.client.post(self.save, data).json()["added"], 0)
        self.assertEqual(list(available_labels().values_list("number", flat=True)), [C, B])
        self.conn.request.assert_not_called()

    def test_invalid_batches_fail_before_any_inserts_and_manual_entry_is_unchanged(self):
        bad_check = A[:-1] + "8"
        for values in ([], [A] * 101, [B, bad_check], [B, "?" * 22], [A, "1"], [A, "０" * 22]):
            self.assertEqual(self.client.post(self.save, {"number": values}).status_code, 400)
        self.assertFalse(CertifiedMail.objects.exists())
        self.assertEqual(add_numbers(bad_check), (1, []))
        self.assertTrue(scanner.valid_label("9205512345678900000006"))

    def test_bad_photos_and_unconfigured_key_cannot_reach_openai(self):
        for form in ({}, {"photo": [photo(), photo()]}, {"photo": SimpleUploadedFile("x.jpg", b"bad")}):
            self.assertIn(self.client.post(self.read, form).status_code, (400, 422))
        with patch.object(scanner, "MAX_BYTES", 1):
            self.assertEqual(self.client.post(self.read, {"photo": photo()}).status_code, 422)
        self.key.return_value = ""
        self.assertContains(self.client.get(self.page), "OpenAI key needed")
        self.assertEqual(self.client.post(self.read, {"photo": photo()}).status_code, 422)
        self.conn.request.assert_not_called()

    def test_untrusted_or_failed_responses_are_never_saved_or_echoed(self):
        for body in (
            b"private", b"{}", b'{"status":"incomplete"}',
            b'{"status":"completed","output":[{"type":"message","content":[{"type":"refusal"}]}]}',
            success([]), success([row("?", True)] * 11), success([row(A, "false")]), success([row(123)]),
        ):
            self.response.read.return_value = body
            result = self.client.post(self.read, {"photo": photo()})
            self.assertEqual(result.status_code, 422)
            self.assertNotIn("private", result.json()["error"])
        for code in (400, 401, 403, 404, 429, 500):
            self.response.status = code
            self.assertEqual(self.client.post(self.read, {"photo": photo()}).status_code, 422)
        self.conn.getresponse.side_effect = TimeoutError("test-secret")
        result = self.client.post(self.read, {"photo": photo()})
        self.assertNotIn("test-secret", result.json()["error"])
        self.assertFalse(CertifiedMail.objects.exists())

    def test_page_manifest_and_csrf(self):
        self.assertContains(self.client.get(reverse("certified_mail")), self.page)
        page = self.client.get(self.page)
        self.assertIn("no-store", page.headers["Cache-Control"])
        self.assertContains(page, 'capture="environment"')
        manifest = self.client.get(reverse("mail_scan_manifest")).json()
        self.assertEqual(manifest["start_url"], self.page)
        self.assertEqual(manifest["display"], "standalone")
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        for url in (self.save, self.read):
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(strict.post(url).status_code, 403)

    @override_settings(DEBUG=False)
    def test_normal_dms_requires_case_change_even_with_a_forged_proxy_header(self):
        remote = Client(HTTP_TAILSCALE_USER_LOGIN="demo@example.invalid")
        self.assertEqual(remote.get(self.page).status_code, 302)
        user = User.objects.create_user(username="tester", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        remote.force_login(user)
        self.assertNotContains(remote.get(reverse("certified_mail")), self.page)
        self.assertEqual(remote.get(self.page).status_code, 403)
        self.assertEqual(remote.post(self.read, {"photo": photo()}).status_code, 403)
        self.assertEqual(remote.post(self.save, {"number": [A]}).status_code, 403)
        self.conn.request.assert_not_called()
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertEqual(remote.get(self.page).status_code, 200)

    @override_settings(DEBUG=False, ROOT_URLCONF="config.phone_urls",
                       PHONE_LOGIN="owner@example.invalid", ALLOWED_HOSTS=["phone.test"],
                       MIDDLEWARE=["config.phone_urls.serve_identity", *settings.MIDDLEWARE])
    def test_phone_identity_and_route_isolation(self):
        client = Client(HTTP_HOST="phone.test:8443", enforce_csrf_checks=True)
        headers = {"HTTP_TAILSCALE_USER_LOGIN": "owner@example.invalid"}
        self.assertEqual(client.get(self.page).status_code, 403)
        self.assertEqual(client.get(self.page, HTTP_TAILSCALE_USER_LOGIN="other").status_code, 403)
        self.assertEqual(client.get(self.page, REMOTE_ADDR="192.0.2.1", **headers).status_code, 403)
        self.assertEqual(client.get(self.page, HTTP_HOST="bad.test", **headers).status_code, 400)
        self.assertEqual(client.get(self.page, **headers).status_code, 200)
        self.assertEqual(client.get("/static/main/scan.js", **headers).status_code, 200)
        for path in ("/", "/cases", "/admin/", "/certified-mail", "/static/main/cases.js"):
            self.assertEqual(client.get(path, **headers).status_code, 404)
        self.assertEqual(client.post(self.save, {"number": [A]}, **headers).status_code, 403)
        self.assertEqual(client.post(self.read, CONTENT_LENGTH="99999999", **headers).status_code, 413)
        headers.update(HTTP_ORIGIN="https://phone.test:8443", HTTP_X_CSRFTOKEN=client.cookies["csrftoken"].value)
        self.assertEqual(client.post(self.save, {"number": [A]}, **headers).json()["added"], 1)
