from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth.models import Permission, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image

from .demand_pdf import PDFConversionError
from .forms import DocumentUploadField
from .models import Case, CaseDocument, DocumentKind, InsuranceCompany, MedicalServiceProvider


def pdf(name="claim.pdf", body=b"Example"):
    return SimpleUploadedFile(name, b"%PDF-1.4\n" + body + b"\n%%EOF", "application/octet-stream")


def package(*members):
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        for member in members:
            archive.writestr(member, b"sample")
    return stream.getvalue()


@override_settings(DEBUG=True)
class CaseDocumentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        provider = MedicalServiceProvider.objects.create(
            name="Demo Clinic", short_name="Demo", address="1 Test Street", tax_id="000000001",
        )
        insurer = InsuranceCompany.objects.create(short_name="DEMO", address="2 Test Street", contact_name="Alex")
        insurer.names.create(name="Demo Insurance")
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

    def print_url(self, document):
        return reverse("case_document_print", args=[document.case_id, document.pk, document.upload_revision])

    def delete_url(self, document):
        return reverse("case_document_delete", args=[document.case_id, document.pk])

    def test_save_and_add_another_saves_upload_and_opens_fresh_case(self):
        add = reverse("case_add")
        response = self.client.post(add, {
            **self.data, "action": "add_another", "ledger": pdf(), "comments": "First case only",
        }, follow=True)
        self.assertRedirects(response, add)
        saved = Case.objects.get()
        self.assertEqual(saved.documents.get().filename, "claim.pdf")
        self.assertContains(response, f"Case created · {saved.case_number}")
        self.assertNotContains(response, "First case only")
        form = response.context["form"]
        self.assertFalse(form.is_bound)
        self.assertEqual(form.initial, {
            "provider": saved.provider_id, "insurance_company": saved.insurance_company_id,
            "claim_number": saved.claim_number, "date_of_loss": saved.date_of_loss,
        })
        self.assertFalse(response.context["uploads"].is_bound)
        self.assertNotContains(response, "claim.pdf")

    def test_save_and_add_another_keeps_invalid_entry_on_screen(self):
        response = self.client.post(reverse("case_add"), {
            **self.data, "action": "add_another", "ledger": SimpleUploadedFile("bad.pdf", b"invalid"),
        })
        self.assertContains(response, "Save and add another")
        self.assertIn("ledger", response.context["uploads"].errors)
        self.assertEqual(response.context["form"]["claim_number"].value(), self.data["claim_number"])
        self.assertFalse(Case.objects.exists())
        self.assertFalse(self.files())

    def test_form_and_detail_show_all_optional_slots(self):
        case = self.create_case()
        self.assertFalse(case.documents.exists())
        self.assertFalse(self.root.exists())
        for url in (reverse("case_add"), self.edit, self.detail):
            page = self.client.get(url)
            self.assertEqual([slot["label"] for slot in page.context["slots"]], [
                "Assignment of benefits", "CMS 1500", "Ledger", "Explanation of benefits", "Bundled documents",
            ])
            for kind in DocumentKind:
                self.assertContains(page, kind.label)
            if url != self.detail:
                self.assertContains(page, 'enctype="multipart/form-data"')
                self.assertContains(page, 'type="file"', count=len(DocumentKind))
        self.assertContains(self.client.get(self.detail), "Not uploaded", count=len(DocumentKind))
        self.assertNotContains(self.client.get(self.detail), "print_letter.js")

    def test_print_each_uploaded_pdf_without_letters_or_case_edits(self):
        case = self.create_case(**{kind.value: pdf("same.pdf", kind.value.encode()) for kind in DocumentKind})
        before = self.files()
        page = self.client.get(self.detail)
        self.assertContains(page, "print_letter.js", count=1)
        self.assertContains(page, ">Print</button>", count=len(DocumentKind))
        self.assertNotContains(self.client.get(self.edit), ">Print</button>")
        with patch("main.document_print.convert_to_pdf") as convert:
            for doc in case.documents.all():
                self.assertContains(page, f'aria-label="Print {doc.get_kind_display()}"', count=1)
                self.assertContains(page, f'aria-label="Download {doc.get_kind_display()}"', count=1)
                self.assertContains(page, f'data-pdf-url="{self.print_url(doc)}"', count=1)
                result = self.client.get(self.print_url(doc))
                self.assertEqual(result["Content-Type"], "application/pdf")
                self.assertIn("no-store", result["Cache-Control"])
                self.assertEqual(result.content, pdf(body=doc.kind.encode()).read())
            convert.assert_not_called()
        self.assertEqual(self.files(), before)

    def test_print_uses_case_view_access_and_only_the_selected_revision(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        url = self.print_url(doc)
        remote = Client(HTTP_HOST="testserver")
        self.assertRedirects(remote.get(url), f"/admin/login/?next={url}", fetch_redirect_response=False)
        user = User.objects.create_user("viewer", is_staff=True)
        remote.force_login(user)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(remote.get(url).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.assertContains(remote.get(self.detail), ">Print</button>", count=1)
        self.assertEqual(remote.get(url).content, pdf().read())
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.edit, {**self.data, "ledger": pdf(body=b"Newer")})
        doc.refresh_from_db()
        other = self.create_case(patient_first_name="Robin")
        wrong = reverse("case_document_print", args=[other.pk, doc.pk, doc.upload_revision])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(remote.get(wrong).status_code, 404)
            self.assertEqual(remote.get(url).status_code, 409)
            self.assertEqual(remote.post(self.print_url(doc)).status_code, 405)
            self.assertEqual(remote.get(self.print_url(doc)).content, pdf(body=b"Newer").read())
            Path(doc.file.path).unlink()
            self.assertEqual(remote.get(self.print_url(doc)).status_code, 404)

    def test_print_scans_as_one_page_with_originals_intact(self):
        scans = {}
        for kind, fmt, mode in (("ledger", "PNG", "RGBA"), ("cms_1500", "JPEG", "RGB")):
            stream = BytesIO()
            Image.new(mode, (120, 180), "navy").save(stream, fmt)
            scans[kind] = (f"scan.{fmt}", stream.getvalue())
        case = self.create_case(**{kind: SimpleUploadedFile(*scan) for kind, scan in scans.items()})
        for doc in case.documents.all():
            result = self.client.get(self.print_url(doc))
            self.assertEqual(result["Content-Type"], "application/pdf")
            self.assertTrue(result.content.startswith(b"%PDF-"))
            self.assertIn(b"/Count 1", result.content)
            self.assertEqual(Path(doc.file.path).read_bytes(), scans[doc.kind][1])
        self.assertEqual(len(self.files()), 2)

    def test_conversion_errors_keep_download_available(self):
        case = self.create_case(
            ledger=SimpleUploadedFile("ledger.txt", b"test"),
            cms_1500=SimpleUploadedFile("scan.jpg", b"\xff\xd8\xffinvalid"),
            assignment_of_benefits=SimpleUploadedFile("partial.pdf", b"%PDF-1.7\n"),
        )
        with patch("main.document_print.convert_to_pdf", side_effect=PDFConversionError), self.assertLogs(
            "django.request", level="ERROR",
        ):
            for doc in case.documents.all():
                result = self.client.get(self.print_url(doc))
                self.assertEqual(result.status_code, 503)
                self.assertIn("Download", result.json()["error"])
                self.assertIn("no-store", result["Cache-Control"])
                with closing(self.client.get(self.download_url(doc))) as response:
                    self.assertEqual(b"".join(response.streaming_content), Path(doc.file.path).read_bytes())

    def test_files_are_private_and_only_relative_paths_are_stored(self):
        case = self.create_case(**{kind.value: pdf("Same name.PDF", kind.value.encode()) for kind in DocumentKind})
        self.assertEqual(case.documents.count(), len(DocumentKind))
        with connection.cursor() as cursor:
            cursor.execute("SELECT file, typeof(file) FROM main_casedocument")
            self.assertEqual(set(cursor.fetchall()), {(name, "text") for name in self.files()})
        self.assertEqual(len(self.files()), len(DocumentKind))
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

    def test_word_pages_and_text_convert_only_for_printing(self):
        letters = {
            "assignment_of_benefits": (
                "Assignment.DOCX", package("[Content_Types].xml", "word/document.xml"),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            ),
            "cms_1500": (
                "Letter.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + "WordDocument\0".encode("utf-16-le"),
                "application/msword",
            ),
            "ledger": ("Notas.TXT", "Payment received — gracias.\n".encode("cp1252"), "text/plain"),
            "explanation_of_benefits": (
                "Benefits.pages", package("Index/Document.iwa", "Metadata/Properties.plist"),
                "application/vnd.apple.pages",
            ),
        }
        inputs = self.client.get(reverse("case_add"))
        for field in inputs.context["uploads"].fields.values():
            self.assertTrue({".doc", ".docx", ".txt", ".pages"} <= set(field.widget.attrs["accept"].split(",")))
        case = self.create_case(**{
            kind: SimpleUploadedFile(name, content, "application/octet-stream")
            for kind, (name, content, _) in letters.items()
        })
        self.assertEqual(case.documents.count(), len(letters))
        for doc in case.documents.all():
            name, content, mime = letters[doc.kind]
            doc.full_clean()
            self.assertEqual(doc.filename, name)
            self.assertEqual(Path(doc.file.name).suffix, Path(name).suffix.lower())
            self.assertEqual(doc.size, len(content))
            with closing(self.client.get(self.download_url(doc))) as response:
                self.assertEqual(response["Content-Type"], mime)
                self.assertEqual(response["Content-Disposition"], f'attachment; filename="{name}"')
                self.assertEqual(b"".join(response.streaming_content), content)
            with patch("main.document_print.convert_to_pdf", return_value=b"preview") as convert:
                self.assertEqual(self.client.get(self.print_url(doc)).content, b"preview")
                expected = content.decode("cp1252").encode() if mime == "text/plain" else content
                convert.assert_called_once_with(expected, Path(name).suffix.lower())
            self.assertEqual(Path(doc.file.path).read_bytes(), content)
        self.assertEqual(len(self.files()), len(letters))

    def test_older_pages_and_windows_text_encodings(self):
        for name, data in (
            ("old.pages", package("Index.zip", "Metadata/Properties.plist")),
            ("letter.txt", "Letter to José\r\n".encode("utf-16")),
            ("letter.txt", "Balance – $100".encode("cp1252")),
            ("letter.txt", "Sample".encode("utf-8-sig")),
        ):
            with self.subTest(name=name):
                value = DocumentUploadField("Letter").clean(SimpleUploadedFile(name, data))
                self.assertEqual(value.read(), data)

    def test_incorrect_or_unsupported_letter_types_are_rejected(self):
        word = package("[Content_Types].xml", "word/document.xml")
        for name, data in (
            ("generic.docx", package("example.txt")),
            ("truncated.pages", b"PK\x03\x04abc"),
            ("renamed.pages", word),
            ("macro.docx", package("[Content_Types].xml", "word/document.xml", "word/vbaProject.bin")),
            ("wrong.doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1other"),
            ("wrong.docx", package("Index/Document.iwa")),
            ("wrong.txt", b"abc\x00def"), ("renamed.txt", word), ("renamed.txt", b"%PDF-1.4\n"),
            ("macro.docm", word), ("folder.zip", package("Index/Document.iwa")),
        ):
            with self.subTest(name=name):
                result = self.client.post(reverse("case_add"), {
                    **self.data, "ledger": SimpleUploadedFile(name, data),
                })
                self.assertIn("ledger", result.context["uploads"].errors)
        self.assertFalse(Case.objects.exists())
        self.assertFalse(self.files())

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

    def test_adding_and_replacing_a_bundle_keeps_the_individual_documents(self):
        case = self.create_case(
            assignment_of_benefits=pdf(), cms_1500=pdf(), ledger=pdf(), explanation_of_benefits=pdf(),
        )
        originals = self.files()
        for name in ("bundle.pdf", "updated.pdf"):
            with self.captureOnCommitCallbacks(execute=True):
                result = self.client.post(self.edit, {**self.data, "bundled_documents": pdf(name)})
                self.assertRedirects(result, self.detail)
            bundle = case.documents.get(kind="bundled_documents")
            self.assertEqual(bundle.filename, name)
            self.assertEqual(self.files(), originals | {bundle.file.name})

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

    def test_delete_only_removes_the_selected_attachment_and_allows_new_upload(self):
        case = self.create_case(**{kind.value: pdf("same.pdf", kind.value.encode()) for kind in DocumentKind})
        page = self.client.get(self.edit)
        self.assertContains(page, 'class="delete-document"', count=len(DocumentKind))
        self.assertNotContains(self.client.get(self.detail), 'class="delete-document"')
        self.assertNotContains(self.client.get(reverse("case_add")), 'class="delete-document"')
        original = Case.objects.values().get(pk=case.pk)
        remaining = self.files()
        for doc in list(case.documents.all()):
            with self.subTest(kind=doc.kind):
                url = self.delete_url(doc)
                self.assertContains(page, f'data-url="{url}"')
                self.assertContains(page, f'data-revision="{doc.upload_revision}"')
                self.assertNotContains(page, doc.file.name)
                with self.captureOnCommitCallbacks(execute=True) as callbacks:
                    response = self.client.post(url, {
                        "revision": doc.upload_revision, "claim_number": "Unsaved", "comments": "Unsaved",
                    })
                self.assertEqual(response.status_code, 204)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertFalse(callbacks)
                self.assertFalse(CaseDocument.objects.filter(pk=doc.pk).exists())
                self.assertEqual(Case.objects.values().get(pk=case.pk), original)
                remaining.remove(doc.file.name)
                self.assertEqual(self.files(), remaining)
                self.assertEqual(set(case.documents.values_list("file", flat=True)), remaining)
                with self.assertLogs("django.request", level="WARNING"):
                    self.assertEqual(self.client.get(self.download_url(doc)).status_code, 404)
                    self.assertEqual(self.client.post(url, {"revision": doc.upload_revision}).status_code, 404)
        self.assertNotContains(self.client.get(self.edit), 'class="delete-document"')
        self.assertContains(self.client.get(self.detail), "Not uploaded", count=len(DocumentKind))
        self.assertRedirects(self.client.post(self.edit, {**self.data, "ledger": pdf("new.pdf")}), self.detail)
        self.assertEqual(case.documents.get().filename, "new.pdf")

    def test_delete_rejects_a_stale_tab_even_after_replacement_with_the_same_filename(self):
        case = self.create_case(ledger=pdf())
        old = case.documents.get()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(self.edit, {**self.data, "ledger": pdf(body=b"Newer")})
        current = case.documents.get()
        self.assertEqual(old.pk, current.pk)
        self.assertNotEqual(old.upload_revision, current.upload_revision)
        with self.assertLogs("django.request", level="WARNING"):
            for data in ({}, {"revision": old.upload_revision}):
                self.assertEqual(self.client.post(self.delete_url(old), data).status_code, 409)
        with self.assertRaises(CaseDocument.DoesNotExist):
            old.delete_upload()
        self.assertEqual(case.documents.get().file.name, current.file.name)
        self.assertEqual(self.files(), {current.file.name})
        self.assertEqual(Path(current.file.path).read_bytes(), pdf(body=b"Newer").read())

    def test_delete_requires_csrf_post_matching_case_and_change_access(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        url = self.delete_url(doc)
        data = {"revision": doc.upload_revision}
        other = self.create_case(patient_first_name="Robin")
        csrf_client = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        remote = Client(HTTP_HOST="testserver")
        self.assertRedirects(remote.post(url, data), f"/admin/login/?next={url}", fetch_redirect_response=False)
        user = User.objects.create_user("reader", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        remote.force_login(user)
        with self.assertLogs("django", level="WARNING"):
            self.assertEqual(remote.post(url, data).status_code, 403)
            self.assertEqual(csrf_client.post(url, data).status_code, 403)
            self.assertEqual(self.client.get(url).status_code, 405)
            self.assertEqual(self.client.delete(url).status_code, 405)
            wrong = reverse("case_document_delete", args=[other.pk, doc.pk])
            self.assertEqual(self.client.post(wrong, data).status_code, 404)
        self.assertEqual(self.files(), {doc.file.name})
        self.assertEqual(case.documents.get().file.name, doc.file.name)
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertEqual(remote.post(url, data).status_code, 204)
        self.assertFalse(self.files())

    def test_delete_rolls_back_storage_and_database_failures_and_can_clear_a_missing_file(self):
        case = self.create_case(ledger=pdf())
        doc = case.documents.get()
        url = self.delete_url(doc)
        data = {"revision": doc.upload_revision}
        for failure in (
            patch.object(doc.file.storage, "delete", side_effect=PermissionError),
            patch.object(connection, "savepoint_commit", side_effect=[IntegrityError("commit"), None]),
        ):
            with failure, self.assertLogs("django.request", level="ERROR"):
                self.assertEqual(self.client.post(url, data).status_code, 503)
            self.assertEqual(case.documents.get().file.name, doc.file.name)
            self.assertEqual(self.files(), {doc.file.name})
            self.assertEqual(Path(doc.file.path).read_bytes(), pdf().read())
        Path(doc.file.path).unlink()
        self.assertEqual(self.client.post(url, data).status_code, 204)
        self.assertFalse(case.documents.exists())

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
        other = self.create_case(patient_first_name="Robin")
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
