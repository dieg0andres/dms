from datetime import UTC, date, datetime
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .certified_mail import add_numbers, change_mailing
from .demands import delete_letter, generate_letter
from .models import Case, DemandLetter
from .test_demands import DemandFixtures


class CaseSelectionFixtures(DemandFixtures):
    def setUp(self):
        super().setUp()
        self.listing = reverse("case_list")
        self.version = str(self.master().pk)
        self.assign_label()
        self.letter = generate_letter(self.case.pk, self.version)
        self.case.refresh_from_db()

    def another(self, *, shared=False, letter=True):
        case = Case.objects.create(
            provider=self.case.provider, insurance_company=self.insurer, claim_number="TEST-2",
            patient_first_name="Sam", patient_last_name="Example", policyholder_is_patient=True,
            date_of_loss="2026-01-01", service_start="2026-01-02", service_end="2026-01-03",
            provider_charge="300", amount_paid="20",
        )
        if shared:
            change_mailing(case.pk, "share", str(self.insurer.pk), self.case.mailing.revision)
        else:
            add_numbers(f"{case.pk:022d}")
            change_mailing(case.pk, "new", str(self.insurer.pk), "")
        if letter:
            generate_letter(case.pk, self.version)
        case.refresh_from_db()
        return case


@override_settings(DEBUG=True)
class CaseSendingTests(CaseSelectionFixtures, TestCase):
    def review(self, *cases, **filters):
        data = {"selected": [case.pk for case in cases], **filters}
        response = self.client.post(self.listing, {**data, "review_sent": "yes"})
        self.assertContains(response, "Save PSD sent date")
        return {**data, "confirm_sent": response.context["review"]["revision"]}

    def test_multiple_dates_saved_in_eastern_time_without_generating_or_touching_other_cases(self):
        second, untouched = self.another(), self.another()
        before = list(DemandLetter.objects.values_list("pk", "file"))
        now = datetime(2027, 1, 2, 3, 10, tzinfo=UTC)
        with patch("main.case_sending.timezone.now", return_value=now):
            data = self.review(self.case, second, sent="no", order="patient")
            self.assertFalse(Case.objects.filter(psd_sent_date__isnull=False).exists())
            result = self.client.post(self.listing, {**data, "psd_sent_date": "2001-01-01"})
        self.assertContains(result, "Marked PSD as sent for 2 cases on Jan 1, 2027.")
        self.assertEqual(list(result.context["page"]), [untouched])
        self.assertEqual(result.context["filters"].order, "patient")
        self.assertEqual(list(DemandLetter.objects.values_list("pk", "file")), before)
        for case in (self.case, second):
            case.refresh_from_db()
            self.assertEqual(case.psd_sent_date, date(2027, 1, 1))
            self.assertEqual(case.updated_at, now)
            self.assertEqual(case.mailing.status, "Sent")
        self.assertContains(self.client.post(self.listing, data), "No sent dates were saved")
        self.assertEqual(Case.objects.filter(psd_sent_date=date(2027, 1, 1)).count(), 2)

    def test_rows_blocked_for_mailing_can_still_be_selected_for_recommendations_unless_closed(self):
        missing = self.another(letter=False)
        Case.objects.filter(pk=missing.pk).update(psd_generated_date=date(2026, 2, 1))
        unlinked = self.another()
        change_mailing(unlinked.pk, "unassign", str(self.insurer.pk), unlinked.mailing.revision)
        closed = self.another()
        closed.close(actor=None, reason=None, other_reason="Done", comment="")
        sent = self.another()
        sent.psd_sent_date = date(2026, 2, 2)
        sent.save()
        result = self.client.post(self.listing, {"status": "all"})
        self.assertContains(result, "Mark PSD as sent")
        self.assertContains(result, 'name="selected"', count=5)
        self.assertContains(result, "data-mail-blocker=", count=3)
        self.assertNotContains(result, 'title="PSD mailing unavailable.')
        self.assertContains(result, 'title="This case is closed."')
        self.assertContains(result, "disabled", count=1)
        for blocked in (missing, unlinked, closed, sent):
            params = {"status": "all", "selected": [self.case.pk, blocked.pk]}
            self.assertNotContains(self.client.post(self.listing, {**params, "review_sent": "yes"}), "Save PSD sent date")
            self.assertContains(self.client.post(self.listing, {**params, "confirm_sent": "x"}), "No sent dates")
        self.assertEqual(list(Case.objects.exclude(psd_sent_date=None)), [sent])
        sent.refresh_from_db()
        self.assertEqual(sent.psd_sent_date, date(2026, 2, 2))

    def test_shared_envelope_shows_hidden_member_and_requires_explicit_confirmation(self):
        shared = self.another(shared=True)
        params = {"q": "Jamie", "selected": [self.case.pk]}
        review = self.client.post(self.listing, {**params, "review_sent": "yes"})
        self.assertEqual(list(review.context["page"]), [self.case])
        dialog = review.content.decode().split('class="sent-envelopes"', 1)[1].split("</dialog>", 1)[0]
        self.assertLess(dialog.index(self.case.case_number), dialog.index(shared.case_number))
        self.assertContains(review, "Also in this envelope")
        self.assertContains(review, "Include 1 additional case")
        data = {**params, "confirm_sent": review.context["review"]["revision"]}
        self.assertContains(self.client.post(self.listing, data), "Confirm all cases")
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())
        saved = self.client.post(self.listing, {**data, "include_shared": "yes"})
        self.assertContains(saved, "Marked PSD as sent for 2 cases")
        self.assertEqual(Case.objects.filter(psd_sent_date=saved.context["page"][0].psd_sent_date).count(), 2)

    def test_selecting_both_members_counts_each_once_and_does_not_require_extra_checkbox(self):
        shared = self.another(shared=True)
        data = self.review(self.case, shared)
        self.assertContains(self.client.post(self.listing, data), "Marked PSD as sent for 2 cases")

    def test_review_warns_if_saved_tracking_differs_and_rechecks_a_replaced_letter(self):
        DemandLetter.objects.filter(pk=self.letter.pk).update(tracking_number="")
        review = self.client.post(self.listing, {"selected": [self.case.pk], "review_sent": "yes"})
        self.assertContains(review, "Check the mailed copy")
        data = self.review(self.case)
        generate_letter(self.case.pk, self.version)
        self.assertContains(self.client.post(self.listing, data), "No sent dates were saved")
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_incomplete_shared_envelope_blocks_every_member_and_entire_batch(self):
        other = self.another()
        data = self.review(self.case, other)
        self.another(shared=True, letter=False)
        result = self.client.post(self.listing, {**data, "include_shared": "yes"})
        self.assertContains(result, "Another case in this envelope needs a saved letter.")
        self.assertContains(result, "No sent dates were saved")
        self.assertContains(result, "data-mail-blocker=", count=2)
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_recheck_revision_and_membership_before_writing_any_dates(self):
        other = self.another()
        data = self.review(self.case, other)
        self.another(shared=True)
        self.assertContains(self.client.post(self.listing, {**data, "include_shared": "yes"}), "selection changed")
        reviewed = self.review(self.case, other)
        delete_letter(self.letter)
        self.assertContains(self.client.post(self.listing, {**reviewed, "include_shared": "yes"}), "No sent dates")
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_bad_or_expired_selection_and_ordinary_table_submissions_never_save(self):
        with patch("main.case_sending.timezone.now", return_value=datetime(2027, 1, 1, 4, 59, tzinfo=UTC)):
            data = self.review(self.case)
        with patch("main.case_sending.timezone.now", return_value=datetime(2027, 1, 1, 5, 0, tzinfo=UTC)):
            self.assertContains(self.client.post(self.listing, data), "No sent dates")
        data = self.review(self.case)
        for selection in ([], ["unknown"], [self.case.pk, 9999], [self.case.pk] * 2):
            self.assertContains(self.client.post(self.listing, {**data, "selected": selection}), "No sent dates")
        self.assertContains(self.client.post(self.listing, {**data, "confirm_sent": "forged"}), "No sent dates")
        self.client.post(self.listing, {"sort": "sent", "selected": [self.case.pk]})
        self.client.get(self.listing, data)
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_case_edit_permission_and_csrf_required_for_review_and_save(self):
        data = self.review(self.case)
        review = {"selected": [self.case.pk], "review_sent": "yes"}
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            self.assertEqual(strict.post(self.listing, data).status_code, 403)
        reader = User.objects.create_user("reader", is_staff=True)
        reader.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(reader)
        with self.settings(DEBUG=False):
            self.assertNotContains(self.client.get(self.listing), 'name="selected"')
            for submission in (review, data):
                self.assertEqual(self.client.post(self.listing, submission).status_code, 403)
            reader.user_permissions.add(Permission.objects.get(codename="change_case"))
            self.assertContains(self.client.post(self.listing, data), "Marked PSD as sent for 1 case")
