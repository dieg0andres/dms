from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .demands import delete_letter, generate_letter
from .models import Case, CaseConflict, CaseHistory, ClosureReason
from .test_case_documents import pdf
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class CaseStatusTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.edit = reverse("case_edit", args=[self.case.pk])
        self.reopen = reverse("case_reopen", args=[self.case.pk])
        self.directory = reverse("closure_reasons")
        self.reason = ClosureReason.objects.create(name="Negotiated resolution")
        self.data = {
            "provider": self.case.provider_id, "insurance_company": self.insurer.pk,
            "patient_first_name": "Jamie", "patient_last_name": "Doe", "policyholder_is_patient": "on",
            "claim_number": "Updated", "date_of_loss": "2026-01-01", "service_start": "2026-01-02",
            "service_end": "2026-01-03", "provider_charge": "12400.00", "amount_paid": "4200.25",
        }

    def close_case(self, **values):
        return self.client.post(self.edit, {**self.data, "action": "close", "reason": self.reason.pk, **values})

    def confirmation(self):
        return {"confirm": "yes", "closure_id": self.case.history.first().pk}

    def test_creation_is_active_and_records_creation_once_even_via_admin(self):
        self.assertFalse(self.case.is_closed)
        self.assertNotContains(self.client.get(reverse("case_add")), "Close Case")
        self.assertContains(self.client.get(self.edit), "Close Case")
        self.assertRedirects(self.client.post(self.edit, {**self.data, "status": "closed"}), self.detail)
        self.assertEqual(self.case.history.get().occurred_at, self.case.created_at)
        for url in (reverse("case_add"), reverse("admin:main_case_add")):
            response = self.client.post(url, {
                **self.data, "patient_first_name": "Robin", "status": "closed", "action": "close",
            })
            self.assertEqual(response.status_code, 302)
            new = Case.objects.latest("pk")
            self.assertEqual(new.status, "active")
            self.assertEqual(new.history.get().action, "created")

    def test_save_and_close_uses_current_time_final_balance_and_pending_uploads(self):
        now = datetime(2027, 1, 2, 3, 10, tzinfo=UTC)
        with patch("main.models.timezone.now", return_value=now):
            response = self.close_case(comment="Final <offer>\naccepted", comments="General note", ledger=pdf(),
                                       closed_at="2000-01-01", occurred_at="1999-01-01", balance="0", actor="forged")
        self.assertRedirects(response, self.detail)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, "closed")
        self.assertEqual(self.case.claim_number, "Updated")
        self.assertEqual(self.case.comments, "General note")
        self.assertEqual(self.case.documents.get().filename, "claim.pdf")
        event = self.case.history.first()
        self.assertEqual(event.occurred_at, now)
        self.assertEqual(event.actor, "")
        self.assertEqual(event.balance, Decimal("5799.75"))
        self.assertEqual(event.reason, self.reason)
        self.assertEqual(event.comment, "Final <offer>\naccepted")
        detail = self.client.get(self.detail)
        for text in ("Reopen Case", "Are you sure you want to reopen this case?", "Closed Jan 1, 2027",
                     "Final &lt;offer&gt;\naccepted", "$5,799.75", "Case history"):
            self.assertContains(detail, text)
        for text in ("Edit case", "Manage documents", "Generate demand letter", "<offer>", self.edit):
            self.assertNotContains(detail, text)

    def test_reopening_requires_current_confirmation_and_preserves_each_cycle(self):
        self.close_case()
        first = self.confirmation()
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.get(self.reopen).status_code, 405)
        for data in ({}, {"confirm": "yes"}, {**first, "confirm": "no"}):
            self.assertRedirects(self.client.post(self.reopen, data), self.detail)
            self.assertEqual(self.case.history.count(), 2)
        self.assertRedirects(self.client.post(self.reopen, {**first, "comment": "Check payment"}), self.edit)
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, "active")
        self.assertContains(self.client.get(self.detail), "Edit case")
        self.assertRedirects(self.close_case(amount_paid="10000", reason="other", other_reason="  One-off  "),
                             self.detail)
        self.assertRedirects(self.client.post(self.reopen, first), self.detail)
        self.case.refresh_from_db()
        self.assertTrue(self.case.is_closed)
        self.assertEqual(list(self.case.history.values_list("action", "balance", "comment")), [
            ("closed", Decimal("0"), ""), ("reopened", None, "Check payment"),
            ("closed", Decimal("5799.75"), ""), ("created", None, ""),
        ])
        self.assertIsNone(self.case.history.first().reason)
        self.assertContains(self.client.get(self.detail), "Other · One-off")
        self.assertFalse(ClosureReason.objects.filter(name="One-off").exists())
        self.assertRedirects(self.client.post(self.reopen, self.confirmation()), self.edit)
        self.assertNotContains(self.client.get(self.edit), "One-off")

    def test_invalid_closure_does_not_save_edits_or_add_shared_reason(self):
        retired = ClosureReason.objects.create(name="Former choice", retired=True)
        for values in (
            {"reason": ""}, {"reason": "bogus"}, {"reason": retired.pk},
            {"reason": "other", "other_reason": "  "}, {"reason": "new", "new_reason": "   "},
            {"reason": "new", "new_reason": "OTHER"}, {"reason": "new", "new_reason": "Negotiated Resolution"},
            {"reason": "new", "new_reason": "Former choice"}, {"reason": "new", "new_reason": "x" * 151},
        ):
            with self.subTest(values=values):
                response = self.close_case(**values)
                self.assertTrue(response.context["closure"].errors)
                self.assertContains(response, "data-show-errors")
        self.close_case(reason="new", new_reason="Invalid date", service_end="2000-01-01")
        self.close_case(reason="new", new_reason="Bad upload", ledger=pdf("bad.exe"))
        self.case.refresh_from_db()
        self.assertFalse(self.case.is_closed)
        self.assertEqual(self.case.history.count(), 1)
        self.assertEqual(self.case.claim_number, "010-AA")
        self.assertFalse(self.case.documents.exists())
        self.assertFalse(ClosureReason.objects.filter(name__in=["Invalid date", "Bad upload"]).exists())

    def test_failed_history_write_rolls_back_edits_new_reason_and_file(self):
        with patch.object(CaseHistory, "save", side_effect=ValidationError("History error")):
            result = self.close_case(reason="new", new_reason="Uncommitted reason", ledger=pdf())
        self.assertContains(result, "History error")
        self.case.refresh_from_db()
        self.assertFalse(self.case.is_closed)
        self.assertEqual(self.case.claim_number, "010-AA")
        self.assertFalse(ClosureReason.objects.filter(name="Uncommitted reason").exists())
        self.assertFalse(self.case.documents.exists())
        self.assertFalse(any(path.is_file() for path in self.root.rglob("*")))

    def test_global_directory_and_historical_labels(self):
        self.assertContains(self.client.get("/"), self.directory)
        self.assertRedirects(self.client.post(self.directory, {"name": "Temporary"}), self.directory)
        temporary = ClosureReason.objects.get(name="Temporary")
        self.assertContains(self.client.get(self.edit), temporary.name)
        remove = reverse("closure_reason_remove", args=[temporary.pk])
        self.assertContains(self.client.get(remove), "Delete closure reason?")
        self.assertRedirects(self.client.post(remove), self.directory)
        self.assertFalse(ClosureReason.objects.filter(pk=temporary.pk).exists())

        self.assertRedirects(self.close_case(reason="new", new_reason="Shared reason"), self.detail)
        event = self.case.history.first()
        reason = event.reason
        self.assertEqual(reason.name, "Shared reason")
        self.client.post(self.reopen, self.confirmation())
        self.assertContains(self.client.get(self.edit), "Shared reason")
        edit = reverse("closure_reason_edit", args=[reason.pk])
        self.assertContains(self.client.post(edit, {"name": "other"}), "reserved")
        self.assertRedirects(self.client.post(edit, {"name": "New wording"}), self.directory)
        self.assertContains(self.client.get(self.edit), "New wording")
        self.assertContains(self.client.get(self.detail), "Shared reason")
        self.assertNotContains(self.client.get(self.detail), "New wording")
        with self.assertRaises(ProtectedError):
            reason.delete()
        remove = reverse("closure_reason_remove", args=[reason.pk])
        self.assertContains(self.client.get(remove), "Retire closure reason?")
        self.assertRedirects(self.client.post(remove), self.directory)
        self.assertNotContains(self.client.get(self.edit), "New wording")
        self.assertTrue(self.close_case(reason=reason.pk).context["closure"].errors)
        self.assertRedirects(self.client.post(reverse("closure_reason_restore", args=[reason.pk])), self.directory)
        self.assertContains(self.client.get(self.edit), "New wording")
        event.refresh_from_db()
        self.assertEqual(event.reason_text, "Shared reason")

    def test_stale_pages_and_admin_cannot_edit_or_delete_closed_records(self):
        self.close_case(ledger=pdf("kept.pdf"))
        doc = self.case.documents.get()
        self.assertRedirects(self.client.get(self.edit), self.detail)
        self.assertRedirects(self.client.post(self.edit, {**self.data, "comments": "stale", "ledger": pdf()}),
                             self.detail)
        self.close_case(reason="new", new_reason="Unwanted")
        with self.assertRaises(CaseConflict):
            self.case.save()
        url = reverse("case_document_delete", args=[self.case.pk, doc.pk])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(url, {"revision": doc.upload_revision}).status_code, 409)
        self.assertTrue(Path(doc.file.path).is_file())
        url = reverse("case_document", args=[self.case.pk, doc.pk])
        self.assertEqual(b"".join(self.client.get(url).streaming_content), pdf().read())
        edit = reverse("admin:main_case_change", args=[self.case.pk])
        self.assertNotContains(self.client.get(edit), 'name="claim_number"')
        delete = reverse("admin:main_case_delete", args=[self.case.pk])
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(edit, self.data).status_code, 403)
            self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
            bulk = self.client.post(reverse("admin:main_case_changelist"), {
                "action": "delete_selected", "_selected_action": self.case.pk, "post": "yes",
            })
            self.assertEqual(bulk.status_code, 403)
        with self.assertRaises(CaseConflict), transaction.atomic():
            Case.objects.filter(pk=self.case.pk).delete()
        self.case.refresh_from_db()
        self.assertTrue(self.case.is_closed)
        self.assertEqual(self.case.comments, "")
        self.assertEqual(self.case.history.count(), 2)
        self.assertEqual(self.case.documents.get().filename, "kept.pdf")
        self.assertFalse(ClosureReason.objects.filter(name="Unwanted").exists())

    def test_closed_demand_letters_are_available_without_generation_or_deletion(self):
        self.assign_label()
        version = self.master()
        self.generate(version)
        letter = self.case.demand_letters.get()
        self.close_case(ledger=pdf("ledger.pdf"), mailing_revision=self.case.mailing.revision)
        delete = reverse("demand_delete", args=[self.case.pk, letter.pk])
        detail = self.client.get(self.detail)
        self.assertContains(detail, "print_letter.js", count=1)
        self.assertContains(detail, ">Print</button>", count=2)
        doc = self.case.documents.get()
        preview = reverse("case_document_print", args=[self.case.pk, doc.pk, doc.upload_revision])
        self.assertContains(detail, f'data-pdf-url="{preview}"')
        self.assertEqual(self.client.get(preview).content, pdf().read())
        for text in ("Print", "Download Word", "Download PDF"):
            self.assertContains(detail, text)
        for url in (delete, self.generate_url):
            self.assertNotContains(detail, url)
        self.assertEqual(self.client.get(delete).status_code, 302)
        self.client.post(delete)
        self.generate(version)
        with self.assertRaises(CaseConflict):
            generate_letter(self.case.pk, str(version.pk))
        with self.assertRaises(CaseConflict):
            delete_letter(letter)
        self.assertEqual(self.case.demand_letters.get(), letter)
        url = reverse("demand_download", args=[self.case.pk, letter.pk])
        self.assertEqual(self.client.get(url).content, Path(letter.file.path).read_bytes())
        with patch("main.demand_files.convert_to_pdf", return_value=b"%PDF-1.7\n%%EOF"):
            url = reverse("demand_pdf", args=[self.case.pk, letter.pk])
            self.assertEqual(self.client.get(url).content, b"%PDF-1.7\n%%EOF")
        self.case.refresh_from_db()
        self.assertIsNotNone(self.case.psd_generated_date)

    def test_dashboard_count_tracks_active_cases_including_zero(self):
        def check_count(expected):
            dashboard = self.client.get("/")
            self.assertContains(dashboard, f'<span class="case-count">{expected}</span>', html=True)
            self.assertContains(dashboard, '<span class="label-count">0</span>', html=True)
            listing = self.client.get(reverse("case_list"))
            self.assertEqual(listing.context["page"].paginator.count, expected)

        check_count(1)
        self.close_case()
        check_count(0)
        self.client.post(reverse("case_add"), {**self.data, "patient_first_name": "Robin"})
        check_count(1)
        self.client.post(self.reopen, self.confirmation())
        check_count(2)

    def test_status_filter_defaults_to_active_and_survives_search_and_sort(self):
        listing = reverse("case_list")
        self.close_case()
        response = self.client.get(listing)
        self.assertContains(response, "No matching cases")
        self.assertContains(response, '<label for="id_status">Case status</label>', html=True)
        self.assertContains(response, """
            <select name="status" id="id_status">
                <option value="all">All</option>
                <option value="closed">Closed</option>
                <option value="active" selected>Active</option>
            </select>
        """, html=True)
        self.assertContains(response, 'name="status"', count=1)
        self.client.post(reverse("case_add"), {**self.data, "patient_first_name": "Robin", "claim_number": "New"})
        active = Case.objects.latest("pk")
        self.assertEqual(list(self.client.get(listing).context["page"]), [active])
        for response in (self.client.post(listing, {"status": "active", "show_status": "closed"}),
                         self.client.get(listing, {"status": "closed"}),
                         self.client.post(listing, {"status": "closed", "q": "Doe", "sort": "balance"})):
            self.assertEqual(list(response.context["page"]), [self.case])
            self.assertContains(response, '<option value="closed" selected>Closed</option>', html=True)
        all_cases = self.client.post(listing, {"status": "all"})
        self.assertEqual(list(all_cases.context["page"]), [active, self.case])
        self.assertEqual(all_cases.context["filters"]["status"].value(), "all")

    @override_settings(DEBUG=False)
    def test_editors_and_viewers_and_username_snapshots(self):
        user = User.objects.create_user("editor", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="add_case"))
        self.client.force_login(user)
        for url in (reverse("case_add"), reverse("admin:main_case_add")):
            self.assertEqual(self.client.post(url, self.data).status_code, 302)
            self.assertEqual(Case.objects.latest("pk").history.get().actor, "editor")
        user.user_permissions.set([Permission.objects.get(codename="change_case")])
        self.assertRedirects(self.close_case(), self.detail)
        event = self.case.history.first()
        self.assertEqual(event.actor, "editor")
        user.username = "reader"
        user.save()
        user.user_permissions.set([Permission.objects.get(codename="view_case")])
        self.assertContains(self.client.get(self.detail), "editor")
        self.assertNotContains(self.client.get(self.detail), "Reopen Case")
        self.assertNotContains(self.client.get(self.directory), "Add reason")
        self.assertEqual(self.client.post(self.directory, {"name": "Unauthorized"}).status_code, 403)
        self.assertEqual(self.client.post(self.reopen, self.confirmation()).status_code, 403)
        self.assertEqual(self.close_case().status_code, 403)
        history = reverse("admin:main_casehistory_change", args=[event.pk])
        self.assertEqual(self.client.get(history).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="view_casehistory"))
        self.assertContains(self.client.get(history), "editor")
        self.assertEqual(self.client.post(history, {}).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertRedirects(self.client.post(self.reopen, self.confirmation()), self.edit)
        self.assertEqual(self.case.history.first().actor, "reader")

    def test_admin_indexes_and_csrf(self):
        index = self.client.get("/admin/")
        for model in ("casehistory", "closurereason"):
            url = reverse(f"admin:main_{model}_changelist")
            self.assertContains(index, url)
            self.assertEqual(self.client.get(url).status_code, 200)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            for url in (self.directory, self.reopen, self.edit):
                self.assertEqual(strict.post(url, {}).status_code, 403)


class CaseStatusMigrationTests(TransactionTestCase):
    def test_existing_cases_keep_their_numbers_dates_and_balances_and_start_active(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0017_merge_lawyer_and_demandletter_pdf")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        provider = old.get_model("main", "MedicalServiceProvider").objects.create(
            name="Demo", address="One", tax_id="012345678")
        insurer = old.get_model("main", "InsuranceCompany").objects.create(
            short_name="Demo", contact_name="Test", address="Two")
        record = old.get_model("main", "Case").objects.create(
            provider=provider, insurance_company=insurer, patient_first_name="Test", patient_last_name="Case",
            policyholder_is_patient=True, claim_number="Old", date_of_loss="2025-01-01", service_start="2025-01-02",
            service_end="2025-01-02", provider_charge="500", amount_paid="500", comments="Original",
        )
        MigrationExecutor(connection).migrate(latest)
        case = Case.objects.get(pk=record.pk)
        self.assertEqual((case.case_number, case.status, case.comments, case.balance),
                         (record.case_number, "active", "Original", Decimal("0")))
        self.assertEqual(case.created_at, record.created_at)
        self.assertEqual(case.updated_at, record.updated_at)
        self.assertEqual(case.history.get().occurred_at, record.created_at)
        self.assertEqual(case.history.get().action, "created")
        self.assertEqual(ClosureReason.objects.count(), 6)
