from datetime import UTC, date, datetime
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models.deletion import ProtectedError
from django.db.migrations.exceptions import IrreversibleError
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .certified_mail import add_numbers, pending_envelopes
from .demands import delete_letter, generate_letter
from .forms import CaseForm
from .models import Case, CaseConflict, CertifiedMail, InsuranceCompany
from .test_demands import DemandFixtures, text


FIRST = "0000 0000 0000 0000 0000 97"
SECOND = "0000000000000000000001"
THIRD = "0000000000000000000022"


@override_settings(DEBUG=True)
class MailTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.directory = reverse("certified_mail")
        self.edit = reverse("case_edit", args=[self.case.pk])
        self.data = {
            "provider": self.case.provider_id, "insurance_company": self.insurer.pk,
            "patient_first_name": "Jamie", "patient_last_name": "Doe", "policyholder_is_patient": "on",
            "claim_number": "010-AA", "date_of_loss": "2026-01-01", "service_start": "2026-01-02",
            "service_end": "2026-01-03", "provider_charge": "12400.00", "amount_paid": "100.22",
        }

    def another_case(self, **kwargs):
        return CaseForm({**self.data, **kwargs}).save()

    def action(self, case, action="assign", revision=""):
        result = self.client.post(reverse("case_mailing", args=[case.pk]), {
            "insurer": case.insurance_company_id, "action": action, "revision": revision,
        }, follow=True)
        case.refresh_from_db()
        return result

    def edit_case(self, **kwargs):
        self.case.refresh_from_db()
        return self.client.post(self.edit, {
            **self.data, "mailing_revision": self.case.mailing.revision if self.case.mailing_id else "",
            "psd_sent_date": self.case.psd_sent_date or "", **kwargs,
        }, follow=True)

    def close_case(self, **kwargs):
        return self.edit_case(action="close", reason="other", other_reason="Test", **kwargs)

    def shared_pair(self):
        self.assign_label()
        other = self.another_case()
        self.action(other, "share", self.case.mailing.revision)
        self.assertEqual(self.case.mailing_id, other.mailing_id)
        return other

    def test_dashboard_shows_only_available_labels_including_zero(self):
        def check_count(expected):
            dashboard = self.client.get("/")
            self.assertContains(dashboard, f'<span class="label-count">{expected}</span>', html=True)
            self.assertEqual(self.client.get(self.directory).context["available"], expected)

        check_count(0)
        add_numbers(f"{FIRST}\n{SECOND}")
        check_count(2)
        self.action(self.case)
        check_count(1)
        self.action(self.case, "unassign", self.case.mailing.revision)
        check_count(2)
        self.action(self.case)
        self.generate(self.master())
        self.edit_case(psd_sent_date="2026-12-31")
        other = self.another_case()
        self.action(other)
        check_count(0)

    def test_shared_envelopes_show_both_references_and_search_one_member_at_a_time(self):
        self.assign_label()
        other = self.another_case(patient_last_name="Del Río", date_of_loss="2026-10-02",
                                  service_start="2026-10-03", service_end="2026-10-03")
        self.action(other, "share", self.case.mailing.revision)
        for url in (self.directory, self.detail, self.edit):
            page = self.client.get(url)
            for member in (self.case, other):
                self.assertContains(page, member.case_name)
                self.assertContains(page, member.case_number)
        for query in (other.case_name, "Del Río", "02OCT26", other.case_number):
            result = self.client.post(self.directory, {"q": query})
            self.assertEqual(list(result.context["page"]), [other.mailing])
        result = self.client.post(self.directory, {"q": "Doe 02OCT26"})
        self.assertFalse(result.context["page"])

    def test_batch_normalizes_and_preserves_order_with_line_errors_and_database_guards(self):
        self.assertContains(self.client.get("/"), self.directory)
        self.assertContains(self.client.get(self.directory), "No tracking numbers yet")
        self.assertContains(self.client.post(self.directory, {"numbers": " \n "}, follow=True), "at least one")
        batch = f"{FIRST}\r\n\n{SECOND}\n{FIRST.replace(' ', '')}\n<script>\n{'５' * 22}\n{THIRD}"
        response = self.client.post(self.directory, {"numbers": batch})
        for item in ("Added 3 tracking numbers", "3 entries skipped", "Line 4", "Repeated in this batch",
                     "&lt;script&gt;", "Enter exactly 22 digits", "3 labels available", FIRST):
            self.assertContains(response, item)
        self.assertEqual(list(CertifiedMail.objects.values_list("number", flat=True)),
                         [FIRST.replace(" ", ""), SECOND, THIRD])
        self.assertContains(self.client.post(self.directory, {"numbers": FIRST}), "Already in inventory")
        for value in (SECOND, "1" * 21, "2" * 23, "a" * 22):
            with self.assertRaises(IntegrityError), transaction.atomic():
                CertifiedMail.objects.create(number=value)

    def test_lost_and_restored_labels_keep_their_identity_and_queue_position(self):
        add_numbers(f"{FIRST}\n{SECOND}\n{THIRD}")
        first, second, third = CertifiedMail.objects.all()
        with patch("main.certified_mail.timezone.now", return_value=datetime(2027, 1, 1, 2, tzinfo=UTC)):
            result = self.client.post(self.directory, {"mark_lost": first.pk})
        first.refresh_from_db()
        self.assertEqual(first.status, "Lost")
        self.assertEqual(first.lost_on, date(2026, 12, 31))
        self.assertContains(result, "Dec 31, 2026")
        self.assertContains(result, "2 labels available")
        self.assertContains(self.client.get("/"), '<span class="label-count">2</span>', html=True)
        self.assertContains(self.client.get(reverse("mail_scan")), '<b>2</b> available')
        self.assertContains(self.client.post(self.directory, {"numbers": FIRST}), "Already in inventory")
        for status, labels in (("Lost", [first]), ("Available", [second, third]), ("Assigned", []), ("Sent", [])):
            result = self.client.post(self.directory, {"status": status})
            self.assertEqual(list(result.context["page"]), labels)
        result = self.client.post(self.directory, {"q": FIRST, "show_status": "Lost"})
        self.assertContains(result, "Restore")
        self.assertContains(self.client.post(self.directory, {"mark_lost": first.pk}), "no longer eligible")
        first.refresh_from_db()
        self.assertEqual(first.lost_on, date(2026, 12, 31))
        self.action(self.case)
        self.assertEqual(self.case.mailing, second)
        result = self.client.post(self.directory, {"restore": first.pk, "status": "Lost", "q": FIRST})
        self.assertEqual(result.context["status"], "Lost")
        self.assertEqual(result.context["query"], FIRST)
        self.assertFalse(result.context["page"])
        self.assertContains(result, "2 labels available")
        first.refresh_from_db()
        self.assertIsNone(first.lost_on)
        self.assertEqual(first.status, "Available")
        self.assertContains(self.client.post(self.directory, {"restore": first.pk}), "no longer eligible")
        other = self.another_case()
        self.action(other, "new")
        self.assertEqual(other.mailing, first)

    def test_shared_label_must_be_unassigned_from_every_case_before_marking_lost(self):
        other = self.shared_pair()
        label = self.case.mailing
        self.assertContains(self.client.post(self.directory, {"mark_lost": label.pk}), "no longer eligible")
        self.assertEqual(label.cases.count(), 2)
        self.action(other, "unassign", label.revision)
        # Historical labels may have no assignment date even while linked.
        CertifiedMail.objects.filter(pk=label.pk).update(assigned_on=None)
        self.assertNotContains(self.client.get(self.directory), 'data-label-id=')
        self.assertContains(self.client.post(self.directory, {"mark_lost": label.pk}), "no longer eligible")
        label.refresh_from_db()
        self.assertIsNone(label.lost_on)
        self.action(self.case, "unassign", label.revision)
        self.assertContains(self.client.post(self.directory, {"mark_lost": label.pk}), "0 labels available")
        self.assertContains(self.action(self.case), "No labels available")
        self.assertIsNone(self.case.mailing_id)

    def test_sent_and_closed_case_labels_block_stale_inventory_actions(self):
        add_numbers(f"{FIRST}\n{SECOND}")
        self.action(self.case)
        self.generate(self.master())
        self.edit_case(psd_sent_date="2027-01-02")
        other = self.another_case()
        self.action(other)
        self.client.post(reverse("case_edit", args=[other.pk]), {
            **self.data, "mailing_revision": other.mailing.revision,
            "action": "close", "reason": "other", "other_reason": "Test",
        })
        other.refresh_from_db()
        self.assertTrue(other.is_closed)
        self.assertEqual([label.status for label in CertifiedMail.objects.all()], ["Sent", "Assigned"])
        for label in CertifiedMail.objects.all():
            for action in ("mark_lost", "restore"):
                self.assertContains(self.client.post(self.directory, {action: label.pk}), "no longer eligible")
        self.assertFalse(CertifiedMail.objects.filter(lost_on__isnull=False).exists())

    def test_label_actions_are_post_only_and_preserve_filters_and_page(self):
        add_numbers("\n".join(f"{n:022d}" for n in range(26)))
        last = CertifiedMail.objects.last()
        self.client.get(self.directory, {"mark_lost": last.pk})
        for invalid in ({"mark_lost": last.pk, "restore": last.pk}, {"mark_lost": "bad"}, {"restore": [1, 2]}):
            self.assertEqual(self.client.post(self.directory, invalid).status_code, 400)
        last.refresh_from_db()
        self.assertIsNone(last.lost_on)
        result = self.client.post(self.directory, {"mark_lost": last.pk, "current_page": "2"})
        self.assertEqual(result.context["page"].number, 2)
        self.assertContains(result, "Restore")
        result = self.client.post(self.directory, {"restore": last.pk, "current_page": "2"})
        self.assertEqual(result.context["page"].number, 2)
        self.assertContains(result, 'data-label-id=')

    def test_first_available_in_entry_order_and_no_double_assignment_or_manual_input(self):
        self.assertContains(self.action(self.case), "No labels available")
        add_numbers(f"{FIRST}\n{SECOND}")
        stale_case = Case.objects.get(pk=self.case.pk)
        with patch("main.certified_mail.timezone.now", return_value=datetime(2027, 1, 1, 2, tzinfo=UTC)):
            self.action(self.case)
        self.assertEqual(self.case.mailing.assigned_on, date(2026, 12, 31))
        self.assertEqual(self.case.tracking_number, FIRST)
        self.assertContains(self.action(self.case), "already has a tracking number")
        with self.assertRaises(CaseConflict):
            stale_case.save()
        for url in (reverse("case_add"), self.edit, reverse("admin:main_case_change", args=[self.case.pk])):
            page = self.client.get(url)
            self.assertNotContains(page, 'name="tracking_number"')
            self.assertNotContains(page, 'name="mailing"')
        self.edit_case(tracking_number=SECOND, mailing=CertifiedMail.objects.last().pk)
        self.case.refresh_from_db()
        self.assertEqual(self.case.tracking_number, FIRST)
        self.assertEqual(CertifiedMail.objects.last().status, "Available")

    def test_choice_of_multiple_envelopes_and_search_by_status_number_case_and_insurer(self):
        add_numbers(f"{FIRST}\n{SECOND}")
        self.action(self.case)
        other = self.another_case()
        prompt = self.client.get(reverse("case_detail", args=[other.pk]))
        for value in ("Share an envelope?", "Use existing number", "Assign new number", "Cancel",
                      FIRST, self.case.case_number):
            self.assertContains(prompt, value)
        self.assertEqual(CertifiedMail.objects.last().status, "Available")
        self.action(other, "assign")  # A new match appeared after the page loaded.
        self.assertIsNone(other.mailing_id)
        self.action(other, "new")
        self.assertEqual(other.mailing.number, SECOND)
        extra = self.another_case()
        self.assertEqual(len(self.client.get(reverse("case_detail", args=[extra.pk])).context["envelopes"]), 2)
        self.action(extra, "share", other.mailing.revision)  # No unused labels left.
        self.assertEqual(extra.mailing, other.mailing)
        for query in (other.case_number, str(other.mailing)):
            result = self.client.post(self.directory, {"status": "Assigned", "q": query})
            self.assertEqual(list(result.context["page"]), [other.mailing])
            self.assertContains(result, "2 cases")
            self.assertContains(result, reverse("case_detail", args=[extra.pk]))
        result = self.client.post(self.directory, {"q": self.insurer.short_name})
        self.assertEqual(len(result.context["page"]), 2)
        self.assertFalse(self.client.post(self.directory, {"status": "Available"}).context["page"])

    def test_new_assignment_requires_active_unsent_case_and_exact_insurer_for_sharing(self):
        self.assign_label()
        insurer = InsuranceCompany.objects.create(short_name=self.insurer.short_name, address="Elsewhere", contact_name="Joe")
        insurer.names.create(name="Different insurer")
        other = self.another_case(insurance_company=insurer.pk)
        self.assertNotContains(self.action(other, "share", self.case.mailing.revision), "Share an envelope?")
        self.assertIsNone(other.mailing_id)
        add_numbers(SECOND)
        self.action(other)
        self.assertEqual(other.mailing.number, SECOND)
        sent = self.another_case()
        Case.objects.filter(pk=sent.pk).update(psd_sent_date="2026-01-01")  # Historical, unlinked case.
        self.assertNotContains(self.action(sent, "share", self.case.mailing.revision), "Assign tracking number")
        self.assertIsNone(sent.mailing_id)
        self.edit_case(insurance_company=insurer.pk)
        self.case.refresh_from_db()
        self.assertEqual(self.case.insurance_company, self.insurer)

    def test_closed_target_and_closed_source_block_fresh_and_stale_requests(self):
        self.assign_label()
        add_numbers(SECOND)
        revision = self.case.mailing.revision
        other = self.another_case()
        self.close_case()
        self.assertFalse(pending_envelopes(self.insurer.pk))
        self.assertNotContains(self.action(self.case, "unassign", revision), "Unassign")
        self.assertTrue(self.case.is_closed)
        self.assertEqual(self.case.mailing.status, "Assigned")
        self.assertContains(self.action(other, "share", revision), "no longer available")
        self.assertIsNone(other.mailing_id)
        self.action(other)
        self.assertEqual(other.mailing.number, SECOND)
        self.action(self.case, "share", other.mailing.revision)
        self.assertNotEqual(self.case.mailing_id, other.mailing_id)
        self.client.post(reverse("case_reopen", args=[self.case.pk]), {
            "confirm": "yes", "closure_id": self.case.history.first().pk,
        })
        self.close_case(return_label="on")
        self.assertNotContains(self.action(self.case), "Assign tracking number")
        self.action(self.case, "share", other.mailing.revision)
        self.assertIsNone(self.case.mailing_id)
        self.assertEqual(CertifiedMail.objects.first().status, "Available")
        self.assertIsNone(CertifiedMail.objects.first().assigned_on)

    def test_return_and_shared_closure_preserve_other_members_and_original_queue_position(self):
        other = self.shared_pair()
        mailing = other.mailing
        assigned = mailing.assigned_on
        add_numbers(SECOND)
        self.assertContains(self.close_case(return_label="on"), "must stay with the other cases")
        self.case.refresh_from_db()
        self.assertFalse(self.case.is_closed)
        self.assertEqual(mailing.cases.count(), 2)
        self.close_case()
        self.case.refresh_from_db()
        self.assertTrue(self.case.is_closed)
        self.assertIsNone(self.case.mailing_id)
        mailing.refresh_from_db()
        self.assertEqual(mailing.members, [other])
        self.assertEqual(mailing.assigned_on, assigned)
        self.action(other, "unassign", mailing.revision)
        self.assertIsNone(other.mailing_id)
        self.action(other)
        self.assertEqual(other.mailing_id, mailing.pk)

    def test_generation_requires_current_assignment_even_after_form_was_opened(self):
        version = self.master()
        Case.objects.update(previous_tracking_number=FIRST)
        self.assertNotContains(self.client.get(self.detail), self.generate_url)
        self.assign_label()
        self.assertContains(self.client.get(self.detail), self.generate_url)
        self.action(self.case, "unassign", self.case.mailing.revision)
        with patch("main.demands.fill_template") as render, patch("main.demands.schedule_pdf") as schedule:
            self.assertContains(self.generate(version), "Assign a certified mail tracking number")
            render.assert_not_called()
            schedule.assert_not_called()
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_generated_date)
        self.assertFalse(self.case.demand_letters.exists())

    def test_old_manual_tracking_date_correction_keeps_the_previous_date(self):
        Case.objects.filter(pk=self.case.pk).update(
            psd_sent_date=date(2026, 1, 6), previous_tracking_number="Manual label",
        )
        detail = self.edit_case(psd_sent_date="2026-01-07")
        self.assertContains(detail, "PSD sent date corrected")
        self.assertContains(detail, "Jan 6, 2026 → Jan 7, 2026")
        self.assertIn("Manual label", self.case.history.first().comment)
        self.assertEqual(self.case.deliveries.get().sent_date, date(2026, 1, 7))

    def test_manual_sent_date_needs_a_saved_letter_and_rechecks_after_deletion(self):
        self.assign_label()
        Case.objects.update(psd_generated_date="2026-01-05")
        self.assertNotContains(self.client.get(self.detail), "Enter sent date")
        self.assertNotContains(self.client.get(self.edit), 'name="psd_sent_date"')
        self.assertContains(self.edit_case(psd_sent_date="2026-01-06"), "Save a pre-suit demand letter first.")
        result = self.generate(self.master())
        self.assertContains(result, "Enter sent date")
        self.assertContains(self.client.get(self.edit), 'name="psd_sent_date"')
        self.case.refresh_from_db()
        form = CaseForm({**self.data, "psd_sent_date": "2026-01-06"}, instance=self.case)
        self.assertTrue(form.is_valid(), form.errors)
        delete_letter(self.case.demand_letters.get())
        with self.assertRaisesMessage(CaseConflict, "Save a pre-suit demand letter first."):
            form.save()
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_sent_date)
        self.assertIsNone(self.case.psd_generated_date)

    def test_sent_confirmation_is_atomic_and_cannot_silently_change_members_or_reuse_sent_label(self):
        other = self.shared_pair()
        stale = self.case.mailing.revision
        extra = self.another_case()
        self.action(extra, "share", stale)
        sent = "2026-12-31"
        version = str(self.master().pk)
        generate_letter(self.case.pk, version)
        generate_letter(other.pk, version)
        blocked = self.edit_case(psd_sent_date=sent, confirm_shared="yes")
        self.assertContains(blocked, "Another case in this envelope needs a saved letter.")
        self.assertNotContains(blocked, 'name="confirm_shared"')
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())
        generate_letter(extra.pk, version)
        self.assertContains(self.edit_case(psd_sent_date=sent), "Confirm the sent date")
        self.assertContains(self.edit_case(psd_sent_date=sent, confirm_shared="yes", mailing_revision=stale),
                            "envelope changed")
        self.assertFalse(Case.objects.filter(psd_sent_date__isnull=False).exists())
        self.assertContains(self.edit_case(psd_sent_date=sent, confirm_shared="yes"), "all 3 cases")
        self.assertEqual(Case.objects.filter(psd_sent_date=sent).count(), 3)
        self.assertFalse(pending_envelopes(self.insurer.pk))
        self.assertContains(self.client.post(self.directory, {"show_status": "Sent"}), "Dec 31, 2026")
        self.action(other, "unassign", other.mailing.revision)
        self.edit_case(psd_sent_date="")
        self.case.refresh_from_db()
        self.assertEqual(self.case.psd_sent_date, date(2026, 12, 31))
        self.assertEqual(self.case.mailing_id, other.mailing_id)
        self.assertEqual(self.case.mailing.status, "Sent")
        self.assertNotContains(self.client.get(self.detail), "Unassign")
        with self.assertLogs("django.request", level="WARNING"):
            delete = reverse("admin:main_case_delete", args=[other.pk])
            self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        # The sent label still protects the case after the letter itself is removed.
        delete_letter(other.demand_letters.get())
        # MailingRecord protects the sent case before the pre-delete hook runs.
        with self.assertRaises(ProtectedError), transaction.atomic():
            other.delete()
        self.close_case()
        result = self.client.post(reverse("case_edit", args=[other.pk]), {
            **self.data, "mailing_revision": other.mailing.revision,
            "psd_sent_date": "2027-01-01", "confirm_shared": "yes",
        })
        self.assertContains(result, "Reopen all cases")
        self.assertEqual(Case.objects.filter(psd_sent_date=sent).count(), 3)

    def test_saved_letters_warn_after_changes_and_keep_their_original_contents(self):
        version = self.master()
        add_numbers(f"{FIRST}\n{SECOND}")
        self.action(self.case)
        self.generate(version)
        self.action(self.case, "unassign", self.case.mailing.revision)
        self.client.post(self.directory, {"mark_lost": CertifiedMail.objects.first().pk})
        self.action(self.case)
        detail = self.client.get(self.detail)
        self.assertContains(detail, "The tracking number has changed")
        self.generate(version)
        latest, original = self.case.demand_letters.all()
        self.assertIn(self.case.tracking_number, text(latest.file.read()))
        original_text = text(original.file.read())
        self.assertIn(FIRST, original_text)
        self.assertNotIn(self.case.tracking_number, original_text)
        self.action(self.case, "unassign", self.case.mailing.revision)
        self.assertContains(self.client.get(self.detail), "The tracking number has changed", count=2)

    def test_admin_inventory_read_only_and_csrf_protected_actions(self):
        self.assign_label()
        index = reverse("admin:main_certifiedmail_changelist")
        self.assertContains(self.client.get("/admin/"), index)
        self.assertContains(self.client.get(index), self.case.tracking_number)
        details = reverse("admin:main_certifiedmail_change", args=[self.case.mailing_id])
        self.assertContains(self.client.get(details), self.case.tracking_number)
        edit = reverse("admin:main_case_change", args=[self.case.pk])
        self.assertNotContains(self.client.get(edit), 'name="psd_sent_date"')
        self.client.post(edit, {**self.data, "psd_sent_date": "2026-01-01", "tracking_number": SECOND})
        self.case.refresh_from_db()
        self.assertIsNone(self.case.psd_sent_date)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            for url in (self.directory, reverse("case_mailing", args=[self.case.pk])):
                self.assertEqual(strict.post(url, {}).status_code, 403)

    @override_settings(DEBUG=False)
    def test_mail_needs_case_permissions(self):
        self.assertNotContains(self.client.get("/"), 'class="label-count"')
        url = reverse("case_mailing", args=[self.case.pk])
        self.assertRedirects(self.client.get(self.directory), f"/admin/login/?next={self.directory}",
                             fetch_redirect_response=False)
        user = User.objects.create_user("reader", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(user)
        self.assertContains(self.client.get("/"), '<span class="label-count">0</span>', html=True)
        self.assertNotContains(self.client.get(self.directory), "Add tracking numbers")
        self.assertNotContains(self.client.get(self.detail), "Assign tracking number")
        self.assertEqual(self.client.post(self.directory, {"numbers": FIRST}).status_code, 403)
        self.assertEqual(self.client.post(url, {"action": "assign"}).status_code, 403)
        add_numbers(SECOND)
        label = CertifiedMail.objects.get(number=SECOND)
        self.assertNotContains(self.client.get(self.directory), "Mark as lost")
        for action in ("mark_lost", "restore"):
            self.assertEqual(self.client.post(self.directory, {action: label.pk}).status_code, 403)
        user.user_permissions.add(Permission.objects.get(codename="change_case"))
        self.assertContains(self.client.post(self.directory, {"mark_lost": label.pk}), "Restore")
        self.assertRedirects(self.client.post(self.directory, {"numbers": FIRST}), self.directory)
        self.action(self.case)
        self.assertEqual(self.case.tracking_number, FIRST)


class CertifiedMailMigrationTests(TransactionTestCase):
    def test_old_manual_values_are_preserved_and_only_valid_labels_are_linked(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0018_case_status")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        provider = old.get_model("main", "MedicalServiceProvider").objects.create(
            name="Demo", address="One", tax_id="012345678")
        insurer = old.get_model("main", "InsuranceCompany").objects.create(
            short_name="Demo", contact_name="Test", address="Two")
        values = [FIRST, FIRST.replace(" ", ""), SECOND, "", "TEST 123"]
        for i, value in enumerate(values):
            old.get_model("main", "Case").objects.create(
                provider=provider, insurance_company=insurer, patient_first_name="Example", patient_last_name="Case",
                policyholder_is_patient=True, claim_number=str(i), date_of_loss="2026-01-01",
                service_start="2026-01-02", service_end="2026-01-02", provider_charge=100, amount_paid=0,
                tracking_number=value, psd_sent_date="2026-03-03" if i == 2 else None,
                status="closed" if i == 0 else "active",
            )
        MigrationExecutor(connection).migrate(latest)
        self.assertEqual(list(Case.objects.order_by("pk").values_list("previous_tracking_number", flat=True)), values)
        first, second = CertifiedMail.objects.all()
        self.assertEqual(first.status, "Assigned")
        self.assertEqual(first.cases.count(), 2)
        self.assertIsNone(first.assigned_on)
        self.assertIsNone(first.lost_on)
        self.assertIsNone(second.lost_on)
        self.assertFalse(pending_envelopes(insurer.pk))  # One member is closed.
        self.assertEqual(second.status, "Sent")
        self.assertEqual(second.sent_date, date(2026, 3, 3))
        self.assertEqual(add_numbers(SECOND)[0], 0)
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(previous)
