from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.db import connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .demands import case_values
from .models import Case, CaseDocument, Correspondence, InsuranceCompany, PaymentAllocation, PaymentRevision
from .test_case_documents import pdf
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class PaymentTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.case.refresh_from_db()
        insurer = InsuranceCompany.objects.create(short_name="North", address="North Road", contact_name="Example")
        insurer.names.create(name="North Example")
        self.second = Case.objects.create(
            provider=self.case.provider, insurance_company=insurer,
            patient_first_name="Sandy", patient_last_name="West", policyholder_is_patient=True,
            claim_number="Claim-X93", date_of_loss="2026-03-01", service_start="2026-03-01",
            service_end="2026-03-02", provider_charge="350.50", amount_paid="50.25",
        )
        self.url = reverse("case_correspondence", args=[self.case.pk])
        self.other_page = reverse("case_detail", args=[self.second.pk])

    def data(self, split=False, **extra):
        ids = [self.case.pk, self.second.pk] if split else [self.case.pk]
        cases = Case.objects.in_bulk(ids)
        return {
            "sender": f"insurer:{self.insurer.pk}", "channel": "mail", "payment_included": "yes",
            "correspondence_date": "2026-12-15", "notes": "Sample distribution", "method": "check",
            "reference": "101 – benefits\n102 – interest and postage",
            "allocation_case": ids, "allocation_state": [cases[pk].updated_at.isoformat() for pk in ids],
            "benefits": ["100.01", "300.25"][:len(ids)], "interest": ["2.05", ""][:len(ids)],
            "penalty": ["", "5.50"][:len(ids)], "postage": ["9.90", ""][:len(ids)],
            "payment_total": "417.71" if split else "", **extra,
        }

    def log(self, split=False, **changes):
        result = self.client.post(self.url, self.data(split, **changes))
        self.assertEqual(result.status_code, 200, result.content)
        return Correspondence.objects.get(pk=result.json()["entry"])

    def change(self, entry, case=None):
        return reverse("change_payment", args=[(case or self.case).pk, entry.pk])

    def test_single_combined_checks_and_later_receipts_affect_only_benefits(self):
        entry = self.log()
        self.assertEqual(entry.correspondence_date, date(2026, 12, 15))
        payment = entry.payments.get()
        self.assertEqual(payment.total, Decimal("111.96"))
        self.assertEqual(payment.reference, self.data()["reference"])
        self.log(method="", reference="", benefits=["20.10"], penalty=["6.04"])
        self.case.refresh_from_db()
        self.assertEqual(self.case.original_balance, Decimal("9899.78"))
        self.assertEqual(self.case.amount_paid, Decimal("100.22"))
        self.assertEqual(self.case.balance, Decimal("9779.67"))
        self.assertFalse(self.case.is_closed)
        page = self.client.get(self.detail)
        self.assertEqual(page.context["receipts"]["benefits"], Decimal("120.11"))
        self.assertEqual(page.context["receipts"]["total"], Decimal("150.05"))
        self.assertContains(page, "Correspondence date Dec 15, 2026")
        self.assertContains(page, "$9,779.67")
        self.assertContains(page, "$9,899.78")
        self.assign_label()
        values = case_values(self.case, ["Demo"], date(2026, 12, 16))
        self.assertEqual((values["AMOUNT PAID"], values["BALANCE"]), ("220.33", "9,779.67"))
        self.case.close(actor=None, reason=None, other_reason="Example", comment="")
        self.assertEqual(self.case.history.first().balance, Decimal("9779.67"))

    def test_shared_receipt_sent_and_unsent_across_insurers_with_one_file(self):
        Case.objects.filter(pk=self.second.pk).update(psd_sent_date=date(2026, 11, 1))
        entry = self.log(True, psd_response="on", attachments=[pdf("shared.pdf")])
        self.assertFalse(entry.psd_response)
        self.assertEqual(self.case.balance, Decimal("9799.77"))
        self.assertEqual(self.second.balance, Decimal("0.00"))
        self.assertEqual(Correspondence.objects.count(), 1)
        self.assertEqual(CaseDocument.objects.count(), 1)
        self.assertEqual(len([p for p in self.root.rglob("*") if p.is_file()]), 1)
        other = self.client.get(self.other_page)
        self.assertTrue(other.context["entries"][0].response_here)
        self.assertContains(other, "$305.75 received")
        self.assertContains(other, "$417.71 across 2 cases")
        self.assertContains(other, "Sample distribution")
        self.assertContains(other, "Correspondence from Insurance company · EXM")
        self.assertContains(self.client.get(self.detail), "$111.96 received")
        self.assertContains(self.client.get(reverse("case_edit", args=[self.second.pk])), "shared.pdf")
        doc = entry.attachments.get()
        preview = reverse("case_document_print", args=[self.second.pk, doc.pk, doc.upload_revision])
        self.assertEqual(self.client.get(preview).content, pdf().read())
        add = reverse("correspondence_attachments", args=[self.second.pk, entry.pk])
        self.assertEqual(self.client.post(add, {"attachments": [pdf("later.pdf")]}).status_code, 200)
        self.assertContains(self.client.get(self.detail), "later.pdf")
        delete = reverse("case_document_delete", args=[self.second.pk, doc.pk])
        self.assertEqual(self.client.post(delete, {"revision": doc.upload_revision}).status_code, 204)
        self.assertNotContains(self.client.get(self.detail), "shared.pdf")
        self.assertFalse(Path(doc.file.path).exists())
        self.assertEqual(self.second.balance, Decimal("0.00"))

    def test_response_correction_changes_only_the_selected_case_and_never_the_amounts(self):
        Case.objects.update(psd_sent_date=date(2026, 11, 1))
        entry = self.log(True, psd_response="on", attachments=[pdf()])
        payment = entry.payments.get()
        amounts = list(payment.allocations.order_by("case_id").values_list("benefits", "interest", "penalty", "postage"))
        self.second.refresh_from_db()
        url = reverse("case_response", args=[self.second.pk, entry.pk])
        result = self.client.post(url, {"state": self.second.updated_at.isoformat(), "response": "no"})
        self.assertEqual(result.status_code, 302)
        self.assertIsNone(self.client.get(self.other_page).context["case"].response_at)
        self.assertEqual(self.client.get(self.detail).context["case"].response_at, entry.received_at)
        self.assertEqual(entry.payments.get().pk, payment.pk)
        self.assertEqual(entry.attachments.count(), 1)
        self.assertEqual(self.second.history.first().action, "response")
        self.assertEqual(amounts, list(payment.allocations.order_by("case_id").values_list(
            "benefits", "interest", "penalty", "postage",
        )))

    def test_replacing_a_payment_recipient_never_transfers_its_psd_response(self):
        third = Case.objects.create(
            provider=self.case.provider, insurance_company=self.insurer, claim_number="Claim-X94",
            patient_first_name="Chris", patient_last_name="North", policyholder_is_patient=True,
            date_of_loss="2026-03-01", service_start="2026-03-01", service_end="2026-03-02",
            provider_charge="500.00", amount_paid="0.00",
        )
        Case.objects.update(psd_sent_date=date(2026, 1, 15))
        entry = self.log(True)
        original = entry.payments.get()
        self.second.refresh_from_db()
        designation = reverse("case_response", args=[self.second.pk, entry.pk])
        self.client.post(designation, {"state": self.second.updated_at.isoformat(), "response": "yes"})
        self.assertTrue(original.allocations.get(case=self.second).psd_response)

        data = self.data(True, revision=original.pk, action="correct")
        data["allocation_case"][1] = third.pk
        data["allocation_state"][1] = third.updated_at.isoformat()
        self.assertEqual(self.client.post(self.change(entry), data).status_code, 200)
        current = entry.payments.get(current=True)
        self.assertFalse(current.allocations.filter(psd_response=True).exists())
        self.assertTrue(original.allocations.get(case=self.second).psd_response)
        third.refresh_from_db()
        self.assertEqual(third.balance, Decimal("199.75"))
        details = self.client.get(reverse("case_detail", args=[third.pk]))
        self.assertEqual(details.context["case"].stage, "due")
        self.assertContains(details, "Mark as PSD response")

        # Adding the former recipient back cannot resurrect its obsolete flag.
        data = self.data(True, revision=current.pk, action="correct")
        self.assertEqual(self.client.post(self.change(entry), data).status_code, 200)
        self.assertFalse(entry.payments.get(current=True).allocations.filter(psd_response=True).exists())

    def test_recording_amounts_for_a_legacy_response_preserves_only_its_owner_flag(self):
        Case.objects.update(psd_sent_date=date(2026, 1, 15))
        entry = self.case.correspondence.create(
            payment_included=True, sender="insurer", sender_name="Example", channel="mail", psd_response=True,
        )
        data = self.data(True, action="correct", revision="0")
        self.assertEqual(self.client.post(self.change(entry), data).status_code, 200)
        rows = entry.payments.get().allocations
        self.assertTrue(rows.get(case=self.case).psd_response)
        self.assertFalse(rows.get(case=self.second).psd_response)

    def test_correction_from_secondary_and_void_with_history(self):
        Case.objects.all().update(psd_sent_date=date(2026, 12, 1))
        entry = self.log(True, psd_response="on", attachments=[pdf()])
        original = entry.payments.get()
        self.assertEqual(original.allocations.filter(psd_response=True).count(), 2)
        url = self.change(entry, self.second)
        data = self.data(True, revision=original.pk, action="correct", benefits=["150.26", "250.00"],
                         method="electronic", reference="revised")
        self.assertEqual(self.client.post(url, data).status_code, 200)
        corrected = entry.payments.get(current=True)
        self.assertEqual(self.second.balance, Decimal("50.25"))
        self.assertEqual(self.case.balance, Decimal("9749.52"))
        self.assertEqual(original.allocations.get(case=self.case).benefits, Decimal("100.01"))
        self.assertEqual(corrected.allocations.filter(psd_response=True).count(), 2)
        self.assertContains(self.client.get(self.detail), "Payment history")
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(url, data).status_code, 409)
            self.assertEqual(self.client.post(url, {"action": "void", "revision": corrected.pk}).status_code, 400)
        void = {"action": "void", "revision": corrected.pk, "void_reason": "Check returned"}
        self.assertEqual(self.client.post(url, void).status_code, 200)
        self.assertEqual(entry.payments.count(), 3)
        self.assertEqual(self.case.balance, self.case.original_balance)
        self.assertEqual(self.second.balance, self.second.original_balance)
        for page in (self.detail, self.other_page):
            result = self.client.get(page)
            self.assertContains(result, "Check returned")
            self.assertContains(result, "claim.pdf")
            self.assertNotContains(result, "Correct payment")
            self.assertEqual(result.context["receipts"]["total"], 0)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(url, void).status_code, 409)
        with transaction.atomic(), self.assertRaises(ProtectedError):
            self.second.delete()

    def test_removed_case_loses_access_and_earlier_revision_is_retained(self):
        entry = self.log(True, attachments=[pdf()])
        doc = entry.attachments.get()
        payment = entry.payments.get()
        data = self.data(revision=payment.pk, action="correct")
        self.assertEqual(self.client.post(self.change(entry), data).status_code, 200)
        self.assertNotContains(self.client.get(self.other_page), entry.notes)
        self.assertEqual(self.second.balance, self.second.original_balance)
        self.assertEqual(payment.allocations.count(), 2)
        with self.assertLogs("django.request", level="WARNING"):
            url = reverse("case_document", args=[self.second.pk, doc.pk])
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(self.change(entry, self.second), data).status_code, 404)

    def test_closed_member_freezes_shared_changes_and_attachments(self):
        entry = self.log(True, attachments=[pdf()])
        doc = entry.attachments.get()
        self.second.close(actor=None, reason=None, other_reason="Resolved", comment="")
        self.assertNotContains(self.client.get(self.detail), "Correct payment")
        self.assertNotContains(self.client.get(self.detail), 'class="delete-document"')
        with self.assertLogs("django.request", level="WARNING"):
            for url, data in [
                (self.change(entry), {"action": "void", "revision": entry.payments.get().pk, "void_reason": "Test"}),
                (reverse("case_document_delete", args=[self.case.pk, doc.pk]), {"revision": doc.upload_revision}),
                (reverse("correspondence_attachments", args=[self.case.pk, entry.pk]), {"attachments": [pdf()]}),
                (self.url, self.data(True)),
            ]:
                self.assertEqual(self.client.post(url, data).status_code, 409)
        self.assertTrue(Path(doc.file.path).exists())
        self.assertEqual(self.second.history.first().balance, Decimal("0"))
        self.assertEqual(PaymentRevision.objects.count(), 1)

    def test_validation_never_partially_credits_or_writes_files(self):
        for changes in [
            {"payment_total": "417.70"}, {"payment_total": ""}, {"payment_total": "417.72"},
            {"allocation_case": [self.case.pk, self.case.pk]}, {"allocation_case": [self.second.pk, 87654]},
            {"benefits": ["-1", "1"]}, {"interest": ["0.001", "0"]}, {"postage": ["8"]},
            {"benefits": ["100.01", "0"], "penalty": ["", ""], "payment_total": "111.96"},
            {"method": "invalid"}, {"correspondence_date": "2026-02-30"}, {"psd_response": "on"},
        ]:
            with self.subTest(changes=changes), self.assertLogs("django.request", level="WARNING"):
                result = self.client.post(self.url, self.data(True, attachments=[pdf()], **changes))
                self.assertEqual(result.status_code, 400, result.content)
        with patch.object(CaseDocument, "store_upload", side_effect=OSError), self.assertLogs("django.request", level="ERROR"):
            self.assertEqual(self.client.post(self.url, self.data(True, attachments=[pdf()])).status_code, 503)
        self.assertFalse(Correspondence.objects.exists())
        self.assertFalse(PaymentRevision.objects.exists())
        self.assertFalse(PaymentAllocation.objects.exists())
        self.assertFalse(any(self.root.rglob("*.pdf")))

    def test_duplicate_submission_and_stale_additional_case_are_blocked(self):
        data = self.data(True)
        self.assertEqual(self.client.post(self.url, data).status_code, 200)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(self.client.post(self.url, data).status_code, 409)
            fresh = self.data(True)
            self.second.save()
            self.assertEqual(self.client.post(self.url, fresh).status_code, 409)
        self.assertEqual(PaymentRevision.objects.count(), 1)

    def test_overpayment_and_cents_filters_ignore_nonbenefits(self):
        self.log(True, benefits=["100.01", "350.25"], payment_total="467.71")
        self.assertEqual(self.second.overpayment, Decimal("50"))
        self.assertContains(self.client.get(self.other_page), "Benefits overpayment · $50.00")
        self.assertFalse(self.second.is_closed)
        for expected, case in (("0", self.second), ("9799.77", self.case)):
            page = self.client.post(reverse("case_list"), {"balance_min": expected, "balance_max": expected})
            self.assertEqual(list(page.context["page"]), [case])
        page = self.client.post(reverse("case_list"), {"sort": "balance"})
        self.assertEqual([case.balance for case in page.context["page"]], [Decimal("0"), Decimal("9799.77")])

    def test_opening_snapshot_survives_prior_amount_correction(self):
        self.case.amount_paid = Decimal("250.00")
        self.case.save()
        self.case.refresh_from_db()
        self.assertEqual(self.case.original_balance, Decimal("9899.78"))
        self.assertEqual(self.case.balance, Decimal("9750.00"))
        self.assertContains(self.client.get(self.detail), "balance before benefits is $9,750.00")

    def test_preexisting_payment_flag_can_be_completed_without_inventing_a_date(self):
        entry = self.case.correspondence.create(
            payment_included=True, sender="other", sender_name="Records", channel="mail",
        )
        self.assertContains(self.client.get(self.detail), "Record amounts")
        data = self.data(action="correct", revision="0")
        self.assertEqual(self.client.post(self.change(entry), data).status_code, 200)
        entry.refresh_from_db()
        self.assertIsNone(entry.correspondence_date)
        self.assertEqual(entry.payments.get().total, Decimal("111.96"))
        self.assertNotContains(self.client.get(self.detail), "Record amounts")

    def test_case_search_and_permissions(self):
        search = reverse("payment_cases")
        for query in ("Claim-X93", "Sandy", self.second.case_number, "Sample West"):
            response = self.client.post(search, {"q": query})
            self.assertIn("no-store", response["Cache-Control"])
            self.assertIn(self.second.pk, {case["id"] for case in response.json()["cases"]})
        entry = self.log(True, attachments=[pdf()])
        payment = entry.payments.get()
        for obj in [payment, payment.allocations.first()]:
            admin = reverse(f"admin:main_{obj._meta.model_name}_change", args=[obj.pk])
            self.assertEqual(self.client.get(admin).status_code, 200)
            with self.assertLogs("django.request", level="WARNING"):
                self.assertEqual(self.client.post(admin, {}).status_code, 403)
        viewer = Client(HTTP_HOST="testserver")
        user = User.objects.create_user("reader", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        viewer.force_login(user)
        page = viewer.get(self.other_page)
        self.assertContains(page, "$305.75 received")
        self.assertNotContains(page, 'class="delete-document"')
        self.assertNotContains(page, "Correct payment")
        with self.settings(DEBUG=False):
            for url in (search, self.url, self.change(entry)):
                self.assertEqual(viewer.post(url, {}).status_code, 403)
        self.second.close(actor=None, reason=None, other_reason="Example", comment="")
        self.assertEqual(self.client.post(search, {"q": "Sandy"}).json()["cases"], [])


class PaymentMigrationTests(TransactionTestCase):
    def test_preserves_existing_case_and_unknown_correspondence_date(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0024_correspondence")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        provider = old.get_model("main", "MedicalServiceProvider").objects.create(
            name="Test", short_name="Test", address="One", tax_id="012345678",
        )
        company = old.get_model("main", "InsuranceCompany").objects.create(
            short_name="Insurer", address="Two", contact_name="Sample",
        )
        case = old.get_model("main", "Case").objects.create(
            provider=provider, insurance_company=company, patient_first_name="Test", patient_last_name="Case",
            claim_number="TEST", policyholder_is_patient=True, date_of_loss="2025-01-01", service_start="2025-01-02",
            service_end="2025-01-02", provider_charge="11000", amount_paid="900.01",
        )
        old.get_model("main", "Correspondence").objects.create(
            case=case, sender="insurer", sender_name="Insurer", channel="mail", payment_included=True,
        )
        MigrationExecutor(connection).migrate(latest)
        live = Case.objects.get()
        self.assertEqual(live.original_balance, Decimal("9099.99"))
        self.assertEqual(live.updated_at, case.updated_at)
        self.assertEqual(live.balance, live.original_balance)
        self.assertIsNone(Correspondence.objects.get().correspondence_date)
        self.assertFalse(PaymentRevision.objects.exists())
        live.amount_paid = Decimal("80.00")
        live.save()
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(previous)
