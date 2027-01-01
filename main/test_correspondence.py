from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import REPLY, Case, CaseDocument, Correspondence, DocumentKind
from .test_case_documents import pdf
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class CorrespondenceTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.case.refresh_from_db()
        self.url = reverse("case_correspondence", args=[self.case.pk])
        self.data = {
            "correspondence_date": "2026-12-30",
            "payment_included": "no", "sender": f"insurer:{self.insurer.pk}", "channel": "email",
            "notes": "Request for records", "document_description": "Request and cover letter",
        }

    def log(self, **changes):
        if changes.get("payment_included") == "yes":
            self.case.refresh_from_db()
            changes["allocation_state"] = self.case.updated_at.isoformat()
        response = self.client.post(self.url, {**self.data, **changes})
        self.assertEqual(response.status_code, 200, response.content)
        return self.case.correspondence.get(pk=response.json()["entry"])

    def attach(self, entry, case=None):
        return reverse("correspondence_attachments", args=[(case or self.case).pk, entry.pk])

    def files(self):
        return {p for p in self.root.rglob("*") if p.is_file()}

    def test_log_before_sending_with_defaults_and_one_automatic_eastern_date(self):
        page = self.client.get(self.detail)
        self.assertContains(page, "+ Log correspondence", count=2)
        self.assertContains(page, "No correspondence yet.")
        self.assertNotContains(page, 'name="psd_response"')
        self.assertNotContains(page, 'name="received_at"')
        form = page.context["correspondence_form"]
        self.assertEqual(form["sender"].value(), self.data["sender"])
        self.assertEqual(form["channel"].value(), "mail")
        self.assertEqual(len(form.fields["sender"].choices), 3)
        self.assertContains(page, "Insurance company — EXM")
        self.assertContains(page, "Medical service provider — Sample West")
        now = datetime(2027, 1, 2, 1, 5, tzinfo=UTC)
        with patch("django.utils.timezone.now", return_value=now):
            entry = self.log(received_at="1999-01-01", actor="Someone", sender_name="Forged")
        self.assertEqual(entry.received_at, now)
        self.assertEqual((entry.sender, entry.sender_name, entry.actor), ("insurer", "EXM", ""))
        self.assertFalse(entry.payment_included or entry.psd_response)
        self.assertFalse(self.files())
        self.assertContains(self.client.get(self.detail), "Jan 1, 2027 · Email")

    def test_payment_and_response_are_independent_and_do_not_change_finances_or_close(self):
        before = self.case.balance, self.case.amount_paid
        payment = {"payment_included": "yes", "allocation_case": self.case.pk, "benefits": "0",
                   "postage": "2", "interest": "0", "penalty": "0"}
        first = self.log(**payment, notes="", document_description="")
        self.assertFalse(first.psd_response)
        self.assign_label()
        self.generate(self.master())
        self.case.refresh_from_db()
        self.case.psd_sent_date = date(2026, 10, 2)
        self.case.save()
        self.assertContains(self.client.get(self.detail), "<span>Response to PSD</span>", html=True)
        denial = self.log(psd_response="on", notes="Denied")
        self.assertTrue(denial.psd_response)
        self.assertFalse(denial.payment_included)
        paid = self.log(psd_response="on", **payment, amount_paid="123", channel="mail")
        self.assertTrue(paid.psd_response and paid.payment_included)
        self.case.refresh_from_db()
        self.assertEqual((self.case.balance, self.case.amount_paid), before)
        self.assertFalse(self.case.is_closed)
        self.assertEqual(self.client.get(self.detail).context["entries"], [paid, denial, first])

    def test_sender_snapshot_custom_names_and_escaped_text(self):
        entry = self.log(sender=f"provider:{self.case.provider_id}", attachments=[pdf()])
        self.case.provider.short_name = "Renamed"
        self.case.provider.save()
        self.assertEqual(entry.sender_name, "Sample West")
        other = self.log(sender="other", other_sender="  Pat & Jo  ", notes="<email>\nSecond line",
                         document_description="<Receipt>", attachments=[pdf()])
        self.assertEqual(other.sender_name, "Pat & Jo")
        page = self.client.get(self.detail)
        for label in ("Correspondence from Medical service provider · Sample West", "Correspondence from Pat &amp; Jo",
                      "&lt;email&gt;\nSecond line", "&lt;Receipt&gt;"):
            self.assertContains(page, label)
        self.assertNotContains(page, "<email>")

    def test_invalid_fields_or_any_invalid_upload_reject_the_whole_entry(self):
        for changes in (
            {"payment_included": ""}, {"payment_included": "unknown"}, {"channel": "invalid"},
            {"sender": "other", "other_sender": "  "}, {"sender": "lawyer"}, {"psd_response": "on"},
            {"sender": f"insurer:{self.insurer.pk + 1}"}, {"unrecognized": pdf()},
            {"attachments": [pdf(), SimpleUploadedFile("wrong.pdf", b"bad")]},
            {"attachments": [pdf(), SimpleUploadedFile("big.pdf", b"%PDF-" + bytes(10 * 1024 * 1024))]},
        ):
            with self.subTest(fields=list(changes)), self.assertLogs("django.request", level="WARNING"):
                response = self.client.post(self.url, {**self.data, "attachments": [pdf()], **changes})
                self.assertEqual(response.status_code, 400)
                self.assertTrue(response.json()["error"])
        self.assertFalse(Correspondence.objects.exists())
        self.assertFalse(CaseDocument.objects.exists())
        self.assertFalse(self.files())

    def test_multiple_files_appear_in_both_places_and_share_download_and_print(self):
        first = self.log(attachments=[pdf("same.pdf", b"one"), pdf("same.pdf", b"two")])
        second = self.log(attachments=[pdf("same.pdf", b"three")])
        self.assertEqual(first.attachments.count(), 2)
        self.assertEqual(second.attachments.count(), 1)
        self.assertEqual(self.case.documents.count(), 3)
        self.assertEqual(len(self.files()), 3)
        page = self.client.get(self.detail)
        self.assertContains(page, "Not uploaded", count=len(DocumentKind))
        self.assertContains(page, "print_letter.js", count=1)
        self.assertContains(page, 'aria-label="Print same.pdf"', count=6)
        self.assertContains(page, f'href="{self.detail}#correspondence-{first.pk}"', count=2)
        self.assertContains(page, "Correspondence from Insurance company · EXM", count=3)
        edit = self.client.get(reverse("case_edit", args=[self.case.pk]))
        self.assertContains(edit, "Correspondence from Insurance company · EXM", count=3)
        self.assertContains(edit, 'type="file"', count=len(DocumentKind))
        self.assertContains(edit, "View correspondence", count=3)
        for doc, data in zip(self.case.documents.order_by("pk"), (b"one", b"two", b"three"), strict=True):
            self.assertEqual(doc.kind, REPLY)
            url = reverse("case_document", args=[self.case.pk, doc.pk])
            preview = reverse("case_document_print", args=[self.case.pk, doc.pk, doc.upload_revision])
            self.assertContains(page, f'data-pdf-url="{preview}"', count=2)
            with closing(self.client.get(url)) as download:
                self.assertEqual(b"".join(download.streaming_content), pdf(body=data).read())
            self.assertEqual(self.client.get(preview).content, pdf(body=data).read())

    def test_append_files_and_delete_just_one_without_changing_the_entry(self):
        entry = self.log(attachments=[pdf("first.pdf")])
        original = entry.attachments.get()
        url = self.attach(entry)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(url, {}).status_code, 400)
        self.assertEqual(self.client.post(url, {
            "attachments": [pdf("extra.pdf"), pdf("more.pdf")], "notes": "Changed",
        }).json()["entry"], entry.pk)
        entry.refresh_from_db()
        self.assertEqual(entry.notes, self.data["notes"])
        delete = reverse("case_document_delete", args=[self.case.pk, original.pk])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(delete, {"revision": "old"}).status_code, 409)
        self.assertEqual(self.client.post(delete, {"revision": original.upload_revision}).status_code, 204)
        self.assertFalse(Path(original.file.path).exists())
        self.assertEqual(len(self.files()), 2)
        self.assertEqual(entry.attachments.count(), 2)
        self.assertNotContains(self.client.get(self.detail), "first.pdf")

    def test_cross_case_and_inconsistent_kinds_are_rejected(self):
        entry = self.log(attachments=[pdf()])
        other = Case.objects.get(pk=self.case.pk)
        other.pk = None
        other._state.adding = True
        other.save()
        doc = entry.attachments.get()
        wrong = reverse("case_document", args=[other.pk, doc.pk])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(self.attach(entry, other), {"attachments": [pdf()]}).status_code, 404)
            self.assertEqual(self.client.get(wrong).status_code, 404)
        doc.case = other
        with self.assertRaises(ValidationError):
            doc.save()
        for kind, parent in ((REPLY, None), (DocumentKind.LEDGER, entry)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                CaseDocument.objects.create(case=self.case, correspondence=parent, kind=kind, file="bad", size=1)
        self.assertEqual(len(self.files()), 1)

    def test_storage_and_database_failures_remove_only_new_files(self):
        entry = self.log(attachments=[pdf()])
        before = self.files()
        storage = CaseDocument._meta.get_field("file").storage
        save = storage.save

        def fail_second(name, upload, **kwargs):
            if upload.name == "second.pdf":
                raise OSError
            return save(name, upload, **kwargs)

        with patch.object(storage, "save", side_effect=fail_second), self.assertLogs("django.request", level="ERROR"):
            response = self.client.post(self.url, {**self.data, "attachments": [pdf(), pdf("second.pdf")]})
            self.assertEqual(response.status_code, 503)
        with patch.object(CaseDocument, "save", side_effect=IntegrityError), self.assertLogs("django.request", level="ERROR"):
            self.assertEqual(self.client.post(self.attach(entry), {"attachments": [pdf()]}).status_code, 503)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.case.correspondence.count(), 1)
        self.assertEqual(self.case.documents.count(), 1)

    def test_closed_cases_are_read_only_even_on_stale_forms(self):
        entry = self.log(attachments=[pdf()])
        doc = entry.attachments.get()
        self.case.close(actor=None, reason=None, other_reason="Resolved", comment="")
        page = self.client.get(self.detail)
        self.assertContains(page, entry.notes)
        self.assertContains(page, 'aria-label="Print claim.pdf"', count=2)
        self.assertNotContains(page, "Log correspondence")
        self.assertNotContains(page, "Add attachments")
        self.assertNotContains(page, 'class="delete-document"')
        url = reverse("case_document_delete", args=[self.case.pk, doc.pk])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(self.url, self.data).status_code, 409)
            self.assertEqual(self.client.post(self.attach(entry), {"attachments": [pdf()]}).status_code, 409)
            self.assertEqual(self.client.post(url, {"revision": doc.upload_revision}).status_code, 409)
        self.assertEqual(len(self.files()), 1)

    def test_case_permissions_and_read_only_admin(self):
        entry = self.log()
        admin = reverse("admin:main_correspondence_change", args=[entry.pk])
        self.assertContains(self.client.get(admin), entry.notes)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(admin, {}).status_code, 403)
        client = Client(HTTP_HOST="testserver")
        self.enterContext(self.settings(DEBUG=False))
        self.assertEqual(client.post(self.url, self.data).status_code, 302)
        user = User.objects.create_user("staff", is_staff=True)
        client.force_login(user)
        user.user_permissions.add(Permission.objects.get(codename="view_correspondence"))
        self.assertEqual(client.get(admin).status_code, 403)
        self.assertEqual(client.get(self.detail).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.assertContains(client.get(admin), entry.notes)
        self.assertContains(client.get(self.detail), entry.notes)
        self.assertNotContains(client.get(self.detail), "Log correspondence")
        self.assertEqual(client.post(self.url, self.data).status_code, 403)
        self.assertEqual(client.post(self.attach(entry), {"attachments": [pdf()]}).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertEqual(client.post(self.url, self.data).status_code, 200)
        self.assertEqual(self.case.correspondence.first().actor, "staff")
        self.assertEqual(client.get(self.url).status_code, 405)

    def test_case_deletion_retires_attachments_after_commit(self):
        self.log(attachments=[pdf(), pdf()])
        with self.captureOnCommitCallbacks(execute=True):
            result = self.client.post(reverse("admin:main_case_delete", args=[self.case.pk]), {"post": "yes"})
            self.assertEqual(result.status_code, 302)
            self.assertEqual(len(self.files()), 2)
        self.assertFalse(self.files())
        self.assertFalse(Correspondence.objects.exists())
