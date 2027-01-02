import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from email.message import Message
from io import BytesIO
from pathlib import Path
from threading import Event
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from django.contrib.auth.models import Permission, User
from django.core.files import locks
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, connection, connections, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .certified_mail import add_numbers, change_mailing
from .demand_files import letter_pdf
from .demand_pdf import PDFConversionError
from .demands import delete_letter, letter_date, read_document
from .letter_filenames import demand_letter_filename
from .models import Case, DemandLetter, DemandTemplate, DocumentKind, InsuranceCompany, MedicalServiceProvider
from .test_demand_docx import ALL, sample_docx


def text(data):
    with ZipFile(BytesIO(data)) as document:
        return "".join(ElementTree.fromstring(document.read("word/document.xml")).itertext())


class ProviderNameMigrationTests(TransactionTestCase):
    def test_legacy_filename_and_offices_survive_short_name_backfill(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0014_provider_contacts")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        offices = [
            old.get_model("main", "MedicalServiceProvider").objects.create(
                name="Harbor Medical Center", address=address, tax_id="012345678",
            ) for address in ("East", "West")
        ]
        insurer = old.get_model("main", "InsuranceCompany").objects.create(
            short_name="Demo", address="Main", contact_name="Contact",
        )
        case = old.get_model("main", "Case").objects.create(
            provider=offices[1], insurance_company=insurer, patient_first_name="Alex", patient_last_name="Sample",
            claim_number="Test", policyholder_is_patient=True, date_of_loss="2026-10-02",
            service_start="2026-10-03", service_end="2026-10-03", provider_charge=500, amount_paid=0,
        )
        template = old.get_model("main", "DemandTemplate").objects.create(
            filename="Master.docx", file="template.docx", size=1, sha256="a" * 64,
        )
        letter = old.get_model("main", "DemandLetter").objects.create(
            case=case, template=template, file="original.docx", size=1, sha256="b" * 64,
        )
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(list(MedicalServiceProvider.objects.values_list("pk", "name", "short_name")),
                         [(office.pk, office.name, office.name) for office in offices])
        saved = DemandLetter.objects.get(pk=letter.pk)
        self.assertEqual(saved.case.provider_id, offices[1].pk)
        self.assertEqual(saved.filename, "PSD - Harbor - Sample - 02OCT26.docx")
        self.assertEqual(saved.file.name, "original.docx")
        MedicalServiceProvider.objects.filter(pk=offices[1].pk).update(short_name="Harbor West")
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate([("main", "0019_certified_mail")])


class DemandFixtures:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(override_settings(MEDIA_ROOT=self.root))
        self.client = Client(HTTP_HOST="localhost")
        self.page = reverse("document_templates")
        self.insurer = InsuranceCompany.objects.create(short_name="EXM", address="1 & 2 Way\nSuite 7", contact_name="Example Claims")
        self.official = self.insurer.names.create(name="Example Insurer")
        self.other = self.insurer.names.create(name="Other Name")
        self.case = Case.objects.create(
            provider=MedicalServiceProvider.objects.create(
                name="Sample Clinic", short_name="Sample West", address="10 St", tax_id="012345678",
            ),
            insurance_company=self.insurer, claim_number="010-AA", date_of_loss="2026-01-01",
            patient_first_name="Jamie", patient_middle_name="Jo", patient_last_name="Doe",
            policyholder_is_patient=True, service_start="2026-01-02", service_end="2026-01-03",
            provider_charge="12400.00", amount_paid="100.22",
        )
        self.generate_url = reverse("demand_generate", args=[self.case.pk])
        self.detail = reverse("case_detail", args=[self.case.pk])

    def assign_label(self):
        add_numbers("0000 9999 0000 9999 0000 99")
        change_mailing(self.case.pk, "assign", str(self.insurer.pk), None)
        self.case.refresh_from_db()

    def upload(self, data, name="master.docx"):
        return self.client.post(self.page, {"template": SimpleUploadedFile(name, data)})

    def activate(self, version):
        return self.client.post(reverse("template_activate", args=[version.pk]), follow=True)

    def master(self, content=ALL):
        self.assertRedirects(self.upload(sample_docx(content)), self.page)
        version = DemandTemplate.objects.latest("pk")
        self.assertContains(self.activate(version), f"Active · v{version.pk}")
        return version

    def generate(self, version):
        return self.client.post(self.generate_url, {
            "version": version.pk, "generation_revision": Case.objects.get(pk=self.case.pk).generation_revision,
        }, follow=True)


@override_settings(DEBUG=True)
class DemandTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.assign_label()

    def test_upload_preview_activate_and_restore_without_an_account(self):
        self.assertContains(self.client.get(self.page), "No active template")
        self.assertNotContains(self.client.get(self.detail), self.generate_url)
        original = sample_docx()
        self.assertRedirects(self.upload(original), self.page)
        v1 = DemandTemplate.objects.get()
        self.assertFalse(v1.active)
        self.assertTrue(v1.file.name.startswith("document-templates/pre-suit-demand/"))
        self.assertEqual(Path(v1.file.path).stat().st_mode & 0o777, 0o600)
        response = self.client.get(reverse("template_download", args=[v1.pk]))
        self.assertEqual(response.content, original)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("attachment", response["Content-Disposition"])
        sample = self.client.get(reverse("template_sample", args=[v1.pk]))
        self.assertIn("SAMPLE-123", text(sample.content))
        self.assertNotIn("010-AA", text(sample.content))
        self.assertFalse(DemandLetter.objects.exists())
        self.assertContains(self.activate(v1), "Active · v1")
        self.assertContains(self.client.get(self.detail), self.generate_url)
        self.upload(sample_docx("NEW " + ALL))
        self.assertEqual(DemandTemplate.objects.get(active=True), v1)
        v2 = DemandTemplate.objects.latest("pk")
        self.assertContains(self.activate(v2), "Restore v1")
        self.assertContains(self.activate(v1), "Restore v2")
        self.assertEqual(DemandTemplate.objects.get(active=True), v1)
        self.assertEqual(read_document(v1), original)
        with self.assertRaises(IntegrityError), transaction.atomic():
            DemandTemplate.objects.filter(pk=v2.pk).update(active=True)

    def test_invalid_upload_does_not_replace_active_or_create_files(self):
        v1 = self.master()
        for name, data, message in (
            ("bad.doc", b"word", "saved as .docx"),
            ("bad.docx", b"plain text", "Choose a valid"),
            ("bad.docx", sample_docx(ALL.replace("[DATE]", "[WRONG]")), "Missing fields"),
        ):
            with self.subTest(name=name):
                self.assertContains(self.upload(data, name), message)
        self.assertEqual(DemandTemplate.objects.get(active=True), v1)
        self.assertEqual(DemandTemplate.objects.count(), 1)
        self.assertEqual(len(list(self.root.rglob("*.docx"))), 1)

    def test_legacy_department_is_blank_in_samples_and_generated_letters(self):
        field = "[DEPARTMENT, if available]"
        page = self.client.get(self.page)
        self.assertNotContains(page, field)
        self.assertNotContains(page, "1 optional field")
        version = self.master(ALL.replace("[INSURANCE COMPANY ADDRESS]", field + "|[INSURANCE COMPANY ADDRESS]"))
        sample = self.client.get(reverse("template_sample", args=[version.pk]))
        self.assertIn("Sample Claims Team |100 Example Avenue", text(sample.content))

        self.assertContains(self.generate(version), "Nothing was sent")
        letter = text(read_document(DemandLetter.objects.get()))
        self.assertIn("Example Claims |1 & 2 Way", letter)
        self.assertNotIn(field, letter)

    def test_letters_use_only_the_current_official_contact(self):
        version = self.master()
        self.insurer.personal_contacts.create(
            name="Private Person", email="private@example.org", phone="555-0134", position="Manager",
        )
        self.insurer.contact_name = "Official Recipient"
        self.insurer.save()
        self.assertContains(self.generate(version), "Nothing was sent")
        letter = text(read_document(DemandLetter.objects.get()))
        self.assertIn("Official Recipient", letter)
        for value in ("Example Claims", "Private Person", "private@example.org", "555-0134", "Manager"):
            self.assertNotIn(value, letter)

    def test_saved_and_downloaded_names_use_the_original_case_and_loss_date(self):
        master = self.master()
        provider = self.case.provider
        provider.name = "D.&E# Therapy Services"
        provider.short_name = "D.&E# North"
        provider.save()
        self.case.patient_last_name = "de la Cruz.#"
        self.case.date_of_loss = date(2026, 11, 1)
        self.case.save()
        result = self.generate(master)
        first = DemandLetter.objects.get()
        self.assertEqual(first.filename, "PSD - D&E North - de la Cruz - 01NOV26.docx")
        self.assertContains(result, "<strong>PSD - D&amp;E North - de la Cruz - 01NOV26.docx</strong>")
        self.assertNotContains(result, "Letter #")
        original = read_document(first)
        self.assertIn(provider.name, text(original))
        self.assertNotIn(provider.short_name, text(original))
        self.assertIn(self.case.patient_last_name, text(original))

        provider.name = "St. Mary Clinic"
        provider.short_name = "St. Mary"
        provider.save()
        self.case.patient_last_name = "O’Neil-García"
        self.case.date_of_loss = date(2022, 9, 15)
        self.case.save()
        self.generate(master)
        self.generate(master)
        newest, previous, oldest = DemandLetter.objects.all()
        self.assertEqual(newest.filename, "PSD - St Mary - O’Neil-García - 15SEP22.docx")
        self.assertEqual(newest.filename, previous.filename)
        self.assertNotEqual(newest.file.name, previous.file.name)
        self.assertEqual(oldest.filename, first.filename)
        self.assertEqual(read_document(oldest), original)
        for letter in (oldest, previous, newest):
            response = self.client.get(reverse("demand_download", args=[self.case.pk, letter.pk]))
            header = Message()
            header["Content-Disposition"] = response["Content-Disposition"]
            self.assertEqual(header.get_filename(), letter.filename)
            self.assertEqual(response.content, read_document(letter))

    def test_pdf_uses_saved_word_and_filename_after_case_and_master_changes(self):
        self.case.patient_last_name = "García"
        self.case.save()
        result = self.generate(self.master())
        letter = DemandLetter.objects.get()
        saved = read_document(letter)
        url = reverse("demand_pdf", args=[self.case.pk, letter.pk])
        self.assertContains(result, f'href="{url}"')
        self.assertContains(result, ">Download PDF</a>")
        self.assertContains(result, ">Download Word</a>")
        self.master("New version " + ALL)
        MedicalServiceProvider.objects.update(short_name="Changed")
        Case.objects.filter(pk=self.case.pk).update(
            patient_last_name="Updated", date_of_loss=date(2025, 6, 2),
            psd_sent_date=date(2026, 1, 10), psd_generated_date=date(2026, 1, 9),
        )
        with patch("main.demand_files.convert_to_pdf", return_value=b"rendered PDF") as convert:
            response = self.client.get(url)
            self.assertEqual(self.client.get(url).content, response.content)
        convert.assert_called_once_with(saved)
        self.assertEqual(response.content, b"rendered PDF")
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn("no-store", response["Cache-Control"])
        headers = Message()
        headers["Content-Disposition"] = response["Content-Disposition"]
        self.assertEqual(headers.get_content_disposition(), "attachment")
        self.assertEqual(headers.get_filename(), "PSD - Sample West - García - 01JAN26.pdf")
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_generated_date, date(2026, 1, 9))
        self.assertEqual(self.case.psd_sent_date, date(2026, 1, 10))
        self.assertEqual(DemandLetter.objects.count(), 1)
        self.assertEqual(read_document(DemandLetter.objects.get()), saved)
        letter.refresh_from_db()
        self.assertEqual(list(self.root.rglob("*.pdf")), [Path(letter.pdf_file.path)])
        self.assertEqual(Path(letter.pdf_file.path), Path(letter.file.path).with_suffix(".pdf"))
        self.assertEqual(Path(letter.pdf_file.path).stat().st_mode & 0o777, 0o600)
        self.assertEqual(read_document(letter, pdf=True), response.content)

    def test_pdf_download_requires_case_access_matching_case_and_verified_source(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        url = reverse("demand_pdf", args=[self.case.pk, letter.pk])
        remote = Client(HTTP_HOST="testserver")
        user = User.objects.create_user("reviewer", is_staff=True)
        with patch("main.demand_files.convert_to_pdf", return_value=b"rendered PDF") as convert:
            self.assertRedirects(remote.get(url), f"/admin/login/?next={url}", fetch_redirect_response=False)
            remote.force_login(user)
            with self.assertLogs("django.request", level="WARNING"):
                self.assertEqual(remote.get(url).status_code, 403)
                self.assertEqual(self.client.post(url).status_code, 405)
                self.assertEqual(self.client.get(reverse("demand_pdf", args=[999, letter.pk])).status_code, 404)
            convert.assert_not_called()
            user.user_permissions.add(Permission.objects.get(codename="view_case"))
            word = read_document(letter)
            Path(letter.file.path).write_bytes(b"changed")
            with self.assertLogs("django.request", level="WARNING"):
                self.assertEqual(remote.get(url).status_code, 404)
            convert.assert_not_called()
            Path(letter.file.path).write_bytes(word)
            self.assertEqual(remote.get(url).status_code, 200)
            convert.assert_called_once()
            letter.refresh_from_db()
            Path(letter.pdf_file.path).write_bytes(b"x" * letter.pdf_size)
            with self.assertLogs("django.request", level="WARNING"):
                self.assertEqual(self.client.get(url).status_code, 404)
            convert.assert_called_once()

    @override_settings(DMS_SOFFICE="/not-installed/dms/soffice")
    def test_pdf_unavailable_returns_to_saved_letters_without_affecting_word(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        args = [self.case.pk, letter.pk]
        result = self.client.get(reverse("demand_pdf", args=args), follow=True)
        self.assertContains(result, "PDF downloads need LibreOffice")
        self.assertContains(result, ">Download Word</a>")
        self.assertEqual(self.client.get(reverse("demand_download", args=args)).content, read_document(letter))

    def test_print_uses_the_selected_saved_pdf_for_a_case_viewer(self):
        self.assertNotContains(self.client.get(self.detail), "print_letter.js")
        master = self.master()
        self.generate(master)
        first = DemandLetter.objects.get()
        saved = read_document(first)
        Case.objects.filter(pk=self.case.pk).update(patient_last_name="Changed", psd_sent_date=date(2026, 2, 2))
        self.generate(master)
        self.case.refresh_from_db()
        before = self.case.psd_generated_date, self.case.psd_sent_date
        viewer = User.objects.create_user("print-reviewer", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_case"))
        remote = Client(HTTP_HOST="testserver")
        remote.force_login(viewer)
        page = remote.get(self.detail)
        self.assertContains(page, "/static/main/print_letter.js", count=1)
        self.assertContains(page, ">Print</button>", count=2)
        self.assertNotContains(page, ">Delete</a>")
        for letter in self.case.demand_letters.all():
            url = reverse("demand_pdf", args=[self.case.pk, letter.pk])
            self.assertContains(page, f'data-pdf-url="{url}"', count=1)
        url = reverse("demand_pdf", args=[self.case.pk, first.pk])
        with patch("main.demand_files.convert_to_pdf", return_value=b"test PDF") as convert:
            download = remote.get(url)
            result = remote.get(url, HTTP_ACCEPT="application/pdf, application/json")
        convert.assert_called_once_with(saved)
        self.assertEqual(result.content, download.content)
        self.assertEqual(result["Content-Type"], "application/pdf")
        self.assertEqual(result.content, b"test PDF")
        self.assertIn("no-store", result["Cache-Control"])
        self.case.refresh_from_db()
        self.assertEqual((self.case.psd_generated_date, self.case.psd_sent_date), before)
        self.assertEqual(self.case.demand_letters.count(), 2)
        self.assertEqual(read_document(first), saved)
        first.refresh_from_db()
        self.assertEqual(read_document(first, pdf=True), result.content)
        self.assertEqual(list(self.root.rglob("*.pdf")), [Path(first.pdf_file.path)])

    @override_settings(DMS_SOFFICE="/not-installed/dms/soffice")
    def test_print_failure_returns_a_message_without_redirecting_or_changing_word(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        args = [self.case.pk, letter.pk]
        with self.assertLogs("django.request", level="ERROR"):
            response = self.client.get(reverse("demand_pdf", args=args), HTTP_ACCEPT="application/pdf, application/json")
        self.assertEqual(response.status_code, 503)
        self.assertIn("LibreOffice", response.json()["error"])
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotContains(self.client.get(self.detail), "LibreOffice")
        self.assertEqual(self.client.get(reverse("demand_download", args=args)).content, read_document(letter))

    def test_delete_removes_only_the_selected_copy_and_updates_generated_date_in_eastern_time(self):
        master = self.master()
        original = read_document(master)
        self.generate(master)
        self.case.refresh_from_db()
        self.case.psd_sent_date = date(2026, 6, 2)
        self.case.save()
        ledger = self.case.documents.create(
            kind=DocumentKind.LEDGER, filename="bill.txt", content_type="text/plain", size=4,
            file=SimpleUploadedFile("bill.txt", b"bill"),
        )
        oldest = DemandLetter.objects.get()
        DemandLetter.objects.update(generated_at=datetime(2026, 6, 2, 2, tzinfo=UTC))
        self.generate(master)
        result = self.generate(master)
        newest, middle, _ = DemandLetter.objects.all()
        self.assertEqual(newest.filename, oldest.filename)
        self.assertEqual(newest.filename, middle.filename)
        self.assertContains(result, ">Delete</a>", count=3)
        with patch("main.demand_files.convert_to_pdf", return_value=b"saved PDF"):
            for letter in (oldest, middle, newest):
                letter_pdf(letter)
                letter.refresh_from_db()
        self.assertEqual(len(list(self.root.rglob("*.pdf"))), 3)

        for letter, expected_date in ((middle, letter_date()), (newest, date(2026, 6, 1)), (oldest, None)):
            args = [self.case.pk, letter.pk]
            url = reverse("demand_delete", args=args)
            self.assertContains(result, f'href="{url}"')
            confirmation = self.client.get(url)
            self.assertIn("no-store", confirmation["Cache-Control"])
            self.assertContains(confirmation, letter.filename)
            self.assertContains(confirmation, "Word file, the PDF")
            self.assertContains(confirmation, "Generated ")
            self.assertContains(confirmation, "sent date of Jun 2, 2026")
            self.assertContains(confirmation, f'href="{self.detail}#pre-suit-demand">Cancel</a>')
            self.assertTrue(Path(letter.file.path).exists())
            self.assertTrue(DemandLetter.objects.filter(pk=letter.pk).exists())

            result = self.client.post(url, follow=True)
            self.assertRedirects(result, self.detail + "#pre-suit-demand")
            self.assertContains(result, "Saved letter deleted.", count=1)
            self.assertNotContains(result, url)
            self.assertFalse(Path(letter.file.path).exists())
            self.assertFalse(Path(letter.pdf_file.path).exists())
            self.assertFalse(DemandLetter.objects.filter(pk=letter.pk).exists())
            with self.assertLogs("django.request", level="WARNING"):
                for endpoint in ("demand_download", "demand_pdf"):
                    self.assertEqual(self.client.get(reverse(endpoint, args=args)).status_code, 404)
                self.assertEqual(self.client.post(url).status_code, 404)
            self.case.refresh_from_db()
            self.assertEqual(self.case.psd_generated_date, expected_date)
            self.assertEqual(self.case.psd_sent_date, date(2026, 6, 2))
            self.assertEqual(self.case.tracking_number, "0000 9999 0000 9999 0000 99")
            for remaining in self.case.demand_letters.all():
                self.assertTrue(read_document(remaining))
                self.assertEqual(read_document(remaining, pdf=True), b"saved PDF")

        self.assertNotContains(result, "Saved letters")
        self.assertEqual(read_document(DemandTemplate.objects.get(active=True)), original)
        self.assertEqual(Path(self.case.documents.get(pk=ledger.pk).file.path).read_bytes(), b"bill")
        self.assertContains(self.generate(master), "Nothing was sent")

    def test_delete_requires_case_edit_permission_matching_case_and_csrf_post(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        url = reverse("demand_delete", args=[self.case.pk, letter.pk])
        remote = Client(HTTP_HOST="testserver")
        self.assertRedirects(remote.post(url), f"/admin/login/?next={url}", fetch_redirect_response=False)
        user = User.objects.create_user("reader", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        remote.force_login(user)
        page = remote.get(self.detail)
        self.assertContains(page, "Download PDF")
        self.assertNotContains(page, url)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django", level="WARNING"):
            self.assertEqual(remote.get(url).status_code, 403)
            self.assertEqual(remote.post(url).status_code, 403)
            self.assertEqual(self.client.post(reverse("demand_delete", args=[999, letter.pk])).status_code, 404)
            self.assertEqual(self.client.delete(url).status_code, 405)
            self.assertEqual(strict.post(url).status_code, 403)
        self.assertEqual(strict.head(url).status_code, 200)
        self.assertTrue(read_document(DemandLetter.objects.get()))
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertContains(remote.get(self.detail), url)
        self.assertContains(remote.post(url, follow=True), "Saved letter deleted.")
        self.assertFalse(Path(letter.file.path).exists())

    def test_delete_rolls_back_if_the_file_cannot_be_removed_or_the_database_cannot_commit(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        original = read_document(letter)
        with patch("main.demand_files.convert_to_pdf", return_value=b"paired PDF"):
            letter_pdf(letter)
        letter.refresh_from_db()
        url = reverse("demand_delete", args=[self.case.pk, letter.pk])
        for field in (letter.file, letter.pdf_file):
            with patch.object(field.storage, "delete", side_effect=PermissionError):
                self.assertContains(self.client.post(url, follow=True), "Could not delete the saved letter")
            self.assertEqual(read_document(DemandLetter.objects.get()), original)
            self.assertEqual(read_document(DemandLetter.objects.get(), pdf=True), b"paired PDF")
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_generated_date, letter_date())

        # TestCase wraps the test in a transaction, so the service commits a savepoint.
        with patch.object(connection, "savepoint_commit", side_effect=[IntegrityError("commit"), None]):
            with self.assertRaises(IntegrityError):
                delete_letter(letter)
        self.assertEqual(read_document(DemandLetter.objects.get()), original)
        self.assertEqual(read_document(DemandLetter.objects.get(), pdf=True), b"paired PDF")
        self.assertCountEqual(Path(letter.file.path).parent.iterdir(), [Path(letter.file.path), Path(letter.pdf_file.path)])
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_generated_date, letter_date())

    def test_delete_can_clean_up_a_missing_word_file(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        with patch("main.demand_files.convert_to_pdf", return_value=b"paired PDF"):
            letter_pdf(letter)
        letter.refresh_from_db()
        Path(letter.file.path).unlink()
        with patch("main.demand_files.convert_to_pdf") as convert:
            self.assertEqual(letter_pdf(letter), b"paired PDF")
            convert.assert_not_called()
        url = reverse("demand_delete", args=[self.case.pk, letter.pk])
        self.assertContains(self.client.post(url, follow=True), "Saved letter deleted.")
        self.assertFalse(Path(letter.pdf_file.path).exists())
        self.assertFalse(DemandLetter.objects.exists())
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)

    def test_delete_refreshes_pdf_saved_since_original_lookup(self):
        self.generate(self.master())
        stale = DemandLetter.objects.get()
        with patch("main.demand_files.convert_to_pdf", return_value=b"paired PDF"):
            letter_pdf(DemandLetter.objects.get())
        self.assertFalse(stale.pdf_file)
        delete_letter(stale)
        self.assertFalse(DemandLetter.objects.exists())
        self.assertFalse(list(Path(stale.file.path).parent.iterdir()))

    def test_pdf_save_rollback_and_later_retry(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        word = read_document(letter)
        with patch("main.demand_files.convert_to_pdf", return_value=b"paired PDF"):
            with patch.object(connection, "savepoint_commit", side_effect=[IntegrityError("commit"), None]):
                with self.assertRaisesMessage(PDFConversionError, "Could not save"):
                    letter_pdf(letter)
            letter.refresh_from_db()
            self.assertFalse(letter.pdf_file)
            self.assertIsNone(letter.pdf_size)
            self.assertFalse(letter.pdf_sha256)
            self.assertFalse(list(self.root.rglob("*.pdf")))
            self.assertEqual(read_document(letter), word)
            self.assertEqual(letter_pdf(letter), b"paired PDF")
            self.assertEqual(len(list(self.root.rglob("*.pdf"))), 1)

    def test_filename_handles_unsafe_characters_empty_parts_and_long_unicode_names(self):
        self.case.date_of_loss = date(2004, 2, 29)
        for office, surname, expected in (
            ("  #  A.B/C: \\Clinic", "D#oe<>?*|\"", "PSD - ABC Clinic - Doe - 29FEB04.docx"),
            ("North   Health", "O'Neil  Smith", "PSD - North Health - O'Neil Smith - 29FEB04.docx"),
            (".../#", "#..", "PSD - Provider - Patient - 29FEB04.docx"),
        ):
            with self.subTest(office=office):
                self.case.provider.short_name = office
                self.case.patient_last_name = surname
                self.assertEqual(demand_letter_filename(self.case), expected)
        self.case.provider.short_name = "醫" * 200
        self.case.patient_last_name = "謝" * 100
        name = demand_letter_filename(self.case)
        self.assertLessEqual(len(name.encode("utf-8")), 255)
        self.assertRegex(name, r"^PSD - 醫+ - 謝+ - 29FEB04\.docx$")

    def test_generate_from_current_case_keep_original_and_do_not_send(self):
        self.case.comments = "Internal note about the ledger."
        self.case.save(update_fields=["comments"])
        v1 = self.master(ALL + " [MEDICAL SERVICE PROVIDER NAME ]")
        result = self.generate(v1)
        self.assertContains(result, "Nothing was sent", count=1)
        first = DemandLetter.objects.get()
        self.assertEqual(first.template, v1)
        self.assertTrue(first.file.name.startswith(f"{self.case.case_number}/letters/"))
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_generated_date, letter_date())
        self.assertIsNone(self.case.psd_sent_date)
        url = reverse("demand_download", args=[self.case.pk, first.pk])
        response = self.client.get(url)
        self.assertIn(first.filename, response["Content-Disposition"])
        self.assertIn("no-store", response["Cache-Control"])
        original = response.content
        merged = text(original)
        self.assertNotIn(self.case.comments, merged)
        self.assertNotIn("[", merged)
        self.assertNotIn(self.insurer.short_name, merged)
        self.assertIn("Example InsurerOther Name", merged)
        with ZipFile(BytesIO(original)) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
            self.assertEqual(len(root.findall(".//{*}br")), 2)  # Insurer names and address.

        self.assertEqual(merged.count("Sample Clinic"), 2)
        self.assertEqual(merged.count("Doe, Jamie Jo"), 2)
        for item in ("Example Insurer", "Other Name", "Example Claims", "1 & 2 Way", "Suite 7", "010-AA",
                     "012345678", "12,400.00", "100.22", "9,899.78", "01/02/2026", "01/03/2026",
                     "0000 9999 0000 9999 0000 99"):
            self.assertIn(item, merged)
        v2 = self.master("Updated " + ALL)
        Case.objects.filter(pk=self.case.pk).update(
            policyholder_is_patient=False, policyholder_last_name="Test", policyholder_first_name="Sam",
            patient_last_name="New", psd_sent_date=date(2026, 1, 10),
        )
        self.insurer.short_name = "EXM2"
        self.insurer.save()
        self.other.name = "Revised Official Name"
        self.other.save()
        self.assertContains(self.generate(v2), ">Download Word</a>", count=2)
        second = DemandLetter.objects.latest("pk")
        self.assertNotEqual(second.file.name, first.file.name)
        self.assertEqual(second.template, v2)
        current = text(read_document(second))
        for value in ("Updated", "New, Jamie Jo", "Test, Sam", self.case.tracking_number):
            self.assertIn(value, current)
        self.assertNotIn("Other Name", current)
        self.assertIn("Example InsurerRevised Official Name", current)
        self.assertNotIn("EXM2", current)
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_sent_date, date(2026, 1, 10))
        self.activate(v1)
        self.assertEqual(self.client.get(url).content, original)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.get(reverse("demand_download", args=[999, first.pk])).status_code, 404)
        for item in (self.case, v1):
            with self.assertRaises(ProtectedError):
                item.delete()

    def test_case_has_no_name_picker_and_stale_submissions_cannot_filter_or_add_names(self):
        v1 = self.master()
        detail = self.client.get(self.detail)
        self.assertNotContains(detail, 'name="names"')
        self.assertContains(detail, "EXM")
        self.assertNotContains(detail, "Example Insurer")
        other = InsuranceCompany.objects.create(short_name="Other", contact_name="Unrelated", address="11 St")
        other_name = other.names.create(name="Unrelated Insurer")
        self.insurer.names.create(name="Additional Name")
        self.client.post(self.generate_url, {
            "version": v1.pk, "generation_revision": detail.context["case"].generation_revision,
            "names": [self.other.pk, other_name.pk],
        })
        merged = text(read_document(DemandLetter.objects.get()))
        self.assertIn("Example InsurerOther NameAdditional Name", merged)
        self.assertNotIn("Unrelated Insurer", merged)
        self.assertNotIn("EXM", merged)

    def test_stale_master_or_missing_official_names_cannot_generate(self):
        v1 = self.master()
        v2 = self.master("Updated " + ALL)
        self.assertContains(self.generate(v1), "active template changed")
        self.insurer.names.all().delete()
        self.assertContains(self.generate(v2), "Add an official name")
        self.assertFalse(DemandLetter.objects.exists())
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)

    def test_damaged_file_cannot_be_activated_or_used(self):
        v1 = self.master()
        self.upload(sample_docx("New " + ALL))
        v2 = DemandTemplate.objects.latest("pk")
        Path(v2.file.path).write_bytes(b"x" * v2.size)
        self.assertContains(self.activate(v2), "file has changed")
        self.assertEqual(DemandTemplate.objects.get(active=True), v1)
        Path(v1.file.path).unlink()
        self.assertContains(self.generate(v1), "Could not read the master")
        self.assertFalse(DemandLetter.objects.exists())
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)

    def test_failed_database_write_cleans_new_file_and_rolls_back_generation(self):
        v1 = self.master()
        save = DemandLetter.save

        def fail_second_save(instance, *args, **kwargs):
            if instance.pk:
                raise OSError("Storage failure")
            return save(instance, *args, **kwargs)

        with patch.object(DemandLetter, "save", fail_second_save):
            self.assertContains(self.generate(v1), "No letter was created")
        self.assertFalse(DemandLetter.objects.exists())
        self.assertEqual(list(self.root.rglob("*.docx")), [Path(v1.file.path)])
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)

    def test_local_actions_have_no_role_requirement_and_admin_preserves_history(self):
        v1 = self.master()
        self.assertContains(self.client.get(reverse("admin:main_demandtemplate_changelist")), v1.filename)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.get(reverse("admin:main_demandtemplate_add")).status_code, 403)
        self.client.force_login(User.objects.create_user("tester"))
        self.assertContains(self.generate(v1), "Nothing was sent")
        self.assertRedirects(self.upload(sample_docx()), self.page)
        self.assertContains(self.activate(DemandTemplate.objects.latest("pk")), "Active · v2")
        self.client.logout()
        self.assertContains(self.client.get(reverse("admin:main_demandletter_changelist")), "Download")

    def test_letter_admin_shows_case_names_only_with_case_access(self):
        self.generate(self.master())
        letter = DemandLetter.objects.get()
        listing = reverse("admin:main_demandletter_changelist")
        details = reverse("admin:main_demandletter_change", args=[letter.pk])
        user = User.objects.create_user("archivist", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_demandletter"))
        self.client.force_login(user)
        with self.settings(DEBUG=False):
            for url in (listing, details):
                page = self.client.get(url)
                self.assertContains(page, self.case.case_number)
                self.assertNotContains(page, self.case.case_name)
            user.user_permissions.add(Permission.objects.get(codename="view_case"))
            for url in (listing, details):
                page = self.client.get(url)
                self.assertContains(page, self.case.case_name)
                self.assertContains(page, self.case.case_number)
            self.assertContains(page, reverse("admin:main_case_change", args=[self.case.pk]))

    def test_csrf_and_methods(self):
        v1 = self.master()
        self.enterContext(self.assertLogs("django", level="WARNING"))
        client = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        for url in (reverse("template_activate", args=[v1.pk]), self.generate_url):
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(client.post(url).status_code, 403)
        self.assertEqual(client.post(self.page).status_code, 403)
        self.assertEqual(self.client.post(reverse("demand_generate", args=[999])).status_code, 404)


@override_settings(DEBUG=True)
class BackgroundPDFTests(DemandFixtures, TransactionTestCase):
    def setUp(self):
        super().setUp()
        self.assign_label()
        self.master_version = self.master()
        self.worker = self.enterContext(ThreadPoolExecutor(max_workers=1))
        self.enterContext(patch("main.demand_files._worker", self.worker))
        self.started = Event()
        self.finish = Event()
        self.addCleanup(self.finish.set)

    def delayed_conversion(self, word):
        self.started.set()
        if not self.finish.wait(timeout=10):
            raise AssertionError("Letter generation waited for the PDF")
        return b"background PDF"

    def wait_for_worker(self):
        # The executor has one thread. This runs after its current conversion.
        self.worker.submit(lambda: None).result(timeout=5)

    def test_word_returns_before_background_pdf_and_immediate_print_shares_the_job(self):
        waiting = Event()
        lock = locks.lock

        def observe_lock(file, flags):
            if flags == locks.LOCK_EX:
                waiting.set()
            return lock(file, flags)

        def print_request(url):
            try:
                return Client(HTTP_HOST="localhost").get(url, HTTP_ACCEPT="application/pdf, application/json")
            finally:
                connections.close_all()

        with patch("main.demand_files.convert_to_pdf", side_effect=self.delayed_conversion) as convert:
            self.assertContains(self.generate(self.master_version), "Nothing was sent")
            self.assertTrue(self.started.wait(3))
            letter = DemandLetter.objects.get()
            args = [letter.case_id, letter.pk]
            self.assertFalse(letter.pdf_file)
            word = self.client.get(reverse("demand_download", args=args)).content
            self.assertEqual(word, read_document(letter))
            url = reverse("demand_pdf", args=args)
            with patch.object(locks, "lock", side_effect=observe_lock), ThreadPoolExecutor(max_workers=1) as user:
                result = user.submit(print_request, url)
                try:
                    self.assertTrue(waiting.wait(3))
                    self.assertFalse(result.done())
                finally:
                    self.finish.set()
                self.assertEqual(result.result(timeout=5).content, b"background PDF")
            self.wait_for_worker()
            letter.refresh_from_db()
            self.assertEqual(read_document(letter, pdf=True), b"background PDF")
            self.assertEqual(self.client.get(url).content, b"background PDF")
            convert.assert_called_once_with(word)
            self.assertEqual(len(list(self.root.rglob("*.pdf"))), 1)

    def test_delete_during_conversion_never_recreates_the_letter_or_files(self):
        with patch("main.demand_files.convert_to_pdf", side_effect=self.delayed_conversion):
            self.generate(self.master_version)
            self.assertTrue(self.started.wait(3))
            letter = DemandLetter.objects.get()
            url = reverse("demand_delete", args=[letter.case_id, letter.pk])
            self.assertContains(self.client.post(url, follow=True), "Saved letter deleted.")
            self.finish.set()
            self.wait_for_worker()
        self.assertFalse(DemandLetter.objects.exists())
        self.assertFalse(list(Path(letter.file.path).parent.iterdir()))
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)

    def test_background_failure_leaves_word_available_and_pdf_request_retries(self):
        with self.assertLogs("main.demand_files", level="WARNING"):
            with patch("main.demand_files.convert_to_pdf", side_effect=PDFConversionError):
                self.assertContains(self.generate(self.master_version), "Nothing was sent")
                self.wait_for_worker()
        letter = DemandLetter.objects.get()
        self.assertFalse(letter.pdf_file)
        args = [self.case.pk, letter.pk]
        self.assertEqual(self.client.get(reverse("demand_download", args=args)).content, read_document(letter))
        with patch("main.demand_files.convert_to_pdf", return_value=b"recovered PDF") as convert:
            self.assertEqual(self.client.get(reverse("demand_pdf", args=args)).content, b"recovered PDF")
            letter.refresh_from_db()
            self.assertEqual(read_document(letter, pdf=True), b"recovered PDF")
            convert.assert_called_once()
