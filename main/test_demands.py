import tempfile
from datetime import date
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .demands import letter_date, read_document
from .models import Case, DemandLetter, DemandTemplate, InsuranceCompany, MedicalServiceProvider
from .test_demand_docx import ALL, sample_docx


def text(data):
    with ZipFile(BytesIO(data)) as document:
        return "".join(ElementTree.fromstring(document.read("word/document.xml")).itertext())


@override_settings(DEBUG=True)
class DemandTests(TestCase):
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
            provider=MedicalServiceProvider.objects.create(name="Sample Clinic", address="10 St", tax_id="012345678"),
            insurance_company=self.insurer, claim_number="010-AA", date_of_loss="2026-01-01",
            patient_first_name="Jamie", patient_middle_name="Jo", patient_last_name="Doe",
            policyholder_is_patient=True, service_start="2026-01-02", service_end="2026-01-03",
            provider_charge="12400.00", amount_paid="100.22", tracking_number="0000 9999",
        )
        self.generate_url = reverse("demand_generate", args=[self.case.pk])
        self.detail = reverse("case_detail", args=[self.case.pk])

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
        return self.client.post(self.generate_url, {"version": version.pk}, follow=True)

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

    def test_optional_department_uses_current_insurer_and_keeps_saved_letter(self):
        field = "[DEPARTMENT, if available]"
        self.assertContains(self.client.get(self.page), field)
        version = self.master(ALL.replace("[INSURANCE COMPANY ADDRESS]", field + "|[INSURANCE COMPANY ADDRESS]"))
        sample = self.client.get(reverse("template_sample", args=[version.pk]))
        self.assertIn("PIP Benefits|100 Example Avenue", text(sample.content))

        self.insurer.department = "Claims & Appeals"
        self.insurer.save()
        self.assertContains(self.generate(version), "Nothing was sent")
        first = DemandLetter.objects.get()
        original = read_document(first)
        self.assertIn("Example Claims Claims & Appeals|1 & 2 Way", text(original))

        for empty in ("", "   "):
            self.insurer.department = empty
            self.insurer.save()
            self.assertContains(self.generate(version), "Nothing was sent")
            updated = text(read_document(DemandLetter.objects.latest("pk")))
            self.assertIn("Example Claims |1 & 2 Way", updated)
            self.assertNotIn(field, updated)
        self.assertEqual(read_document(first), original)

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
                     "012345678", "12,400.00", "100.22", "9,899.78", "01/02/2026", "01/03/2026", "0000 9999"):
            self.assertIn(item, merged)
        v2 = self.master("Updated " + ALL)
        Case.objects.filter(pk=self.case.pk).update(
            policyholder_is_patient=False, policyholder_last_name="Test", policyholder_first_name="Sam",
            patient_last_name="New", tracking_number="", psd_sent_date=date(2026, 1, 10),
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
        for value in ("Updated", "New, Jamie Jo", "Test, Sam", "________"):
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
        self.client.post(self.generate_url, {"version": v1.pk, "names": [self.other.pk, other_name.pk]})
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

    def test_csrf_and_methods(self):
        v1 = self.master()
        self.enterContext(self.assertLogs("django", level="WARNING"))
        client = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        for url in (reverse("template_activate", args=[v1.pk]), self.generate_url):
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(client.post(url).status_code, 403)
        self.assertEqual(client.post(self.page).status_code, 403)
        self.assertEqual(self.client.post(reverse("demand_generate", args=[999])).status_code, 404)
