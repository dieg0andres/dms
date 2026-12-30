from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import DocumentUploadField
from .models import Case, CaseDocument, DocumentKind, InsuranceCompany, MedicalServiceProvider


def pdf(name="claim.pdf", body=b"Example"):
    return SimpleUploadedFile(name, b"%PDF-1.4\n" + body + b"\n%%EOF", "application/octet-stream")


@override_settings(DEBUG=True)
class CaseDocumentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        provider = MedicalServiceProvider.objects.create(
            name="Demo Clinic", address="1 Test Street", tax_id="000000001",
        )
        insurer = InsuranceCompany.objects.create(address="2 Test Street", contact_name="Alex")
        insurer.names.create(name="Demo Insurance", is_primary=True)
        cls.data = {
            "provider": provider.pk, "insurance_company": insurer.pk,
            "patient_first_name": "Jamie", "patient_last_name": "Sample", "policyholder_is_patient": "on",
            "claim_number": "DEMO-123", "date_of_loss": "2026-01-01",
            "service_start": "2026-01-02", "service_end": "2026-01-02",
            "provider_charge": "250.00", "amount_paid": "0.00",
        }

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "case-documents"
        self.enterContext(override_settings(MEDIA_ROOT=self.root))

    def create_case(self, **uploads):
        result = self.client.post(reverse("case_add"), {**self.data, **uploads})
        case = Case.objects.latest("pk")
        self.detail = reverse("case_detail", args=[case.pk])
        self.edit = reverse("case_edit", args=[case.pk])
        self.assertRedirects(result, self.detail)
        return case

    def files(self):
        return {p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file()}

    def download_url(self, document):
        return reverse("case_document", args=[document.case_id, document.pk])

    def test_form_and_detail_show_all_four_optional_slots(self):
        case = self.create_case()
        self.assertFalse(case.documents.exists())
        self.assertFalse(self.root.exists())
        for url in (reverse("case_add"), self.edit, self.detail):
            page = self.client.get(url)
            for kind in DocumentKind:
                self.assertContains(page, kind.label)
            if url != self.detail:
                self.assertContains(page, 'enctype="multipart/form-data"')
                self.assertContains(page, 'type="file"', count=4)
        self.assertContains(self.client.get(self.detail), "Not uploaded", count=4)

    def test_files_are_private_and_only_relative_paths_are_stored(self):
        case = self.create_case(**{kind.value: pdf("Same name.PDF", kind.value.encode()) for kind in DocumentKind})
        self.assertEqual(case.documents.count(), 4)
        with connection.cursor() as cursor:
            cursor.execute("SELECT file, typeof(file) FROM main_casedocument")
            self.assertEqual(set(cursor.fetchall()), {(name, "text") for name in self.files()})
        self.assertEqual(len(self.files()), 4)
        for doc in case.documents.all():
            path = Path(doc.file.path)
            self.assertEqual(path.parent, self.root / case.case_number)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertTrue(path.name.startswith(doc.kind + "-"))
            self.assertNotIn("Same name", path.name)
            self.assertEqual(doc.filename, "Same name.PDF")
            self.assertEqual(doc.size, path.stat().st_size)
            self.assertEqual(doc.content_type, "application/pdf")
            page = self.client.get(self.detail)
            self.assertContains(page, self.download_url(doc))
            self.assertNotContains(page, doc.file.name)
            response = self.client.get(self.download_url(doc))
            self.assertEqual(response["Content-Type"], "application/pdf")
            self.assertEqual(response["Content-Disposition"], 'attachment; filename="Same name.PDF"')
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertIn("no-store", response["Cache-Control"])
            self.assertEqual(b"".join(response.streaming_content), pdf(body=doc.kind.encode()).read())
            response.close()

    def test_larger_scan_keeps_permissions_and_original_bytes(self):
        # Force Django's temporary-file upload path as well as the in-memory path.
        data = b"\xff\xd8\xff" + b"x" * 3000000
        case = self.create_case(cms_1500=SimpleUploadedFile("scan.jpeg", data, "image/jpeg"))
        doc = case.documents.get()
        self.assertEqual(doc.content_type, "image/jpeg")
        self.assertEqual(Path(doc.file.path).read_bytes(), data)
        self.assertEqual(Path(doc.file.path).stat().st_mode & 0o777, 0o600)

    def test_edit_without_files_preserves_all_and_replacement_changes_only_one(self):
        case = self.create_case(ledger=pdf(), cms_1500=pdf())
        original = case.documents.get(kind="ledger")
        previous = original.file.name
        other = case.documents.get(kind="cms_1500").file.name
        self.assertRedirects(self.client.post(self.edit, self.data), self.detail)
        self.assertEqual(self.files(), {previous, other})
        image = SimpleUploadedFile("scan.png", b"\x89PNG\r\n\x1a\nExample", "text/html")
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(self.edit, {**self.data, "ledger": image})
            self.assertRedirects(result, self.detail)
            self.assertIn(previous, self.files())
        original.refresh_from_db()
        self.assertEqual(original.content_type, "image/png")
        self.assertEqual(self.files(), {other, original.file.name})
        self.assertNotIn(previous, self.files())
        self.assertEqual(case.documents.count(), 2)

    def test_bad_files_reject_every_change(self):
        case = self.create_case(ledger=pdf("old.pdf"))
        before = self.files()
        invalid = (
            SimpleUploadedFile("fake.pdf", b"Not a PDF", "application/pdf"),
            SimpleUploadedFile("empty.pdf", b""), pdf("test.html"),
            [pdf("first.pdf"), pdf("second.pdf")],
        )
        for file in invalid:
            response = self.client.post(self.edit, {
                **self.data, "claim_number": "changed", "ledger": pdf("new.pdf"), "cms_1500": file,
            })
            self.assertContains(response, "No files were saved")
            self.assertIn("cms_1500", response.context["uploads"].errors)
        with patch.object(DocumentUploadField, "max_bytes", 50):
            result = self.client.post(self.edit, {**self.data, "ledger": pdf(body=b"x" * 51)})
            self.assertContains(result, "no larger than 10 MB")
        self.client.post(self.edit, {**self.data, "amount_paid": "-1", "ledger": pdf("new.pdf")})
        self.assertEqual(self.files(), before)
        case.refresh_from_db()
        self.assertEqual(case.claim_number, self.data["claim_number"])
        self.assertEqual(case.documents.get().filename, "old.pdf")

    def test_second_file_failure_rolls_back_new_paths_and_preserves_originals(self):
        case = self.create_case(assignment_of_benefits=pdf("old.pdf"))
        before = self.files()
        storage = CaseDocument._meta.get_field("file").storage
        save = storage.save

        def fail_second(name, *args, **kwargs):
            if "ledger-" in name:
                raise OSError("Simulated storage failure")
            return save(name, *args, **kwargs)

        with patch.object(storage, "save", side_effect=fail_second), self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(self.edit, {
                **self.data, "claim_number": "changed", "assignment_of_benefits": pdf("new.pdf"), "ledger": pdf(),
            })
        self.assertContains(response, "Could not store")
        self.assertEqual(self.files(), before)
        case.refresh_from_db()
        self.assertEqual(case.claim_number, self.data["claim_number"])
        self.assertEqual(case.documents.get().filename, "old.pdf")

    def test_db_write_failure_cleans_new_file(self):
        with self.assertLogs("django.request", level="ERROR"):
            with patch.object(CaseDocument, "save", side_effect=IntegrityError), self.assertRaises(IntegrityError):
                self.client.post(reverse("case_add"), {**self.data, "ledger": pdf()})
        self.assertFalse(Case.objects.exists())
        self.assertFalse(self.files())

    def test_cannot_mix_cases_or_download_missing_files(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        other = self.create_case()
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.get(reverse("case_document", args=[other.pk, doc.pk])).status_code, 404)
            self.assertEqual(self.client.get("/case-documents/" + doc.file.name).status_code, 404)
            self.assertEqual(self.client.get("/media/" + doc.file.name).status_code, 404)
            Path(doc.file.path).unlink()
            self.assertEqual(self.client.get(self.download_url(doc)).status_code, 404)

    def test_one_per_kind_and_delete_after_commit(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        for kind in ("ledger", "unrecognized"):
            with self.assertRaises(IntegrityError), transaction.atomic():
                CaseDocument.objects.create(case=case, kind=kind, file=doc.file.name, size=doc.size)
        admin = reverse("admin:main_casedocument_changelist")
        self.assertContains(self.client.get(admin), self.download_url(doc))
        self.assertNotContains(self.client.get(admin), doc.file.name)
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("admin:main_case_delete", args=[case.pk]), {"post": "yes"})
            self.assertEqual(result.status_code, 302)
            self.assertTrue(self.files())
        self.assertFalse(CaseDocument.objects.exists())
        self.assertFalse(self.files())

    def test_permissions_cover_download_replace_and_admin(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        url = self.download_url(doc)
        admin = reverse("admin:main_casedocument_change", args=[doc.pk])
        with self.settings(DEBUG=False):
            self.assertRedirects(self.client.get(url), f"/admin/login/?next={url}", fetch_redirect_response=False)
            user = User.objects.create_user("viewer", is_staff=True)
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 403)
            user.user_permissions.add(Permission.objects.get(codename="view_case"))
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            response.close()
            self.assertEqual(self.client.post(self.edit, {**self.data, "ledger": pdf()}).status_code, 403)
            self.assertEqual(self.client.get(admin).status_code, 403)
            user.user_permissions.add(Permission.objects.get(codename="view_casedocument"))
            self.assertContains(self.client.get(admin), doc.filename)
            self.assertNotContains(self.client.get(admin), doc.file.name)
            self.assertEqual(self.client.post(admin, {}).status_code, 403)
