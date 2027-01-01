from datetime import date

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .models import Case
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class BulkRecommendationTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("bulk_recommendations")
        self.listing = reverse("case_list")

    def sent_case(self):
        case = Case.objects.create(
            provider=self.case.provider, insurance_company=self.insurer, claim_number="SAMPLE",
            patient_first_name="Sam", patient_last_name="Example", policyholder_is_patient=True,
            date_of_loss="2026-01-01", service_start="2026-01-02", service_end="2026-01-03",
            provider_charge="300", amount_paid="20",
        )
        Case.objects.filter(pk=case.pk).update(psd_sent_date=date(2026, 2, 2))
        case.refresh_from_db()
        return case

    def review(self, action, *cases, **filters):
        data = {"recommendation": action, "selected": [case.pk for case in cases], **filters}
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("no-store", response["Cache-Control"])
        return response, {**data, "confirm": response.context["review"]["revision"]}

    def apply(self, action, *cases, **filters):
        page, data = self.review(action, *cases, **filters)
        self.assertEqual(self.client.post(self.url, data).status_code, 204)
        return page

    def test_only_eligible_cases_change_after_review_and_confirmation(self):
        sent, answered = self.sent_case(), self.sent_case()
        answered.correspondence.create(
            sender="insurer", sender_name="EXM", channel="mail", payment_included=False, psd_response=True,
        )
        page, data = self.review("resend", self.case, sent, answered,
                                 stage=["pre", "waiting", "due", "received"], order="stage")
        self.assertContains(page, "Confirm 1 change")
        for case in (self.case, sent, answered):
            self.assertContains(page, case.case_number)
        for _, reason in page.context["review"]["excluded"]:
            self.assertContains(page, reason)
        self.assertFalse(Case.objects.exclude(recommendation="").exists())
        self.assertEqual(self.client.post(self.url, data).status_code, 204)
        self.assertEqual(list(Case.objects.filter(recommendation="resend")), [sent])
        self.assertEqual(sent.history.count(), 2)
        self.assertEqual(answered.history.count(), 1)
        self.assertEqual(self.case.history.count(), 1)
        self.assertEqual(self.client.post(self.url, data).status_code, 409)

    def test_replacements_preserve_noops_and_removal_keeps_original_dates(self):
        existing, replacement, fresh = self.sent_case(), self.sent_case(), self.sent_case()
        self.apply("suit", existing)
        existing.refresh_from_db()
        original = existing.recommended_at
        self.apply("closure", replacement, self.case)
        page = self.apply("suit", existing, replacement, fresh)
        self.assertContains(page, "Change from Potential closure")
        self.assertContains(page, "Confirm 2 changes")
        existing.refresh_from_db()
        self.assertEqual(existing.recommended_at, original)
        self.assertEqual(existing.history.count(), 2)
        self.assertEqual(replacement.history.count(), 3)
        self.assertEqual(Case.objects.filter(recommendation="suit").count(), 3)
        self.apply("remove", existing, replacement, fresh, self.case)
        self.assertFalse(Case.objects.exclude(recommendation="").exists())
        self.assertFalse(Case.objects.exclude(recommended_at=None).exists())
        self.assertEqual(Case.objects.filter(psd_sent_date=date(2026, 2, 2)).count(), 3)
        self.assertEqual(replacement.history.count(), 4)
        page, _ = self.review("remove", existing)
        self.assertNotContains(page, "data-confirm-recommendation")

    def test_rejects_wrong_page_filtered_duplicate_and_changed_selections(self):
        sent = self.sent_case()
        data = {"recommendation": "closure", "selected": [self.case.pk]}
        for invalid in ({"selected": []}, {"selected": ["bogus"]}, {"selected": [self.case.pk] * 2},
                        {"q": "No results"}, {"stage": ["due"]}, {"recommendation": "invalid"},
                        {"current_page": "2"}, {"confirm": "forged"}):
            self.assertEqual(self.client.post(self.url, {**data, **invalid}).status_code, 409)
        _, confirm = self.review("closure", self.case, sent)
        self.assertEqual(self.client.post(self.url, {**confirm, "selected": sent.pk}).status_code, 409)
        self.assertEqual(self.client.post(self.url, {**confirm, "recommendation": "suit"}).status_code, 409)
        self.assertEqual(self.client.post(self.url, {**confirm, "label_1": "invalid"}).status_code, 409)
        Case.objects.filter(pk=sent.pk).update(updated_at=timezone.now())
        self.assertEqual(self.client.post(self.url, confirm).status_code, 409)
        self.assertFalse(Case.objects.exclude(recommendation="").exists())

    def test_case_change_permission_csrf_and_actor(self):
        page = self.client.get(self.listing)
        self.assertContains(page, self.url)
        self.assertEqual(self.client.get(self.url).status_code, 405)
        _, confirm = self.review("closure", self.case)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            self.assertEqual(strict.post(self.url, confirm).status_code, 403)
        editor = User.objects.create_user("editor", is_staff=True)
        editor.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(editor)
        with self.settings(DEBUG=False):
            self.assertNotContains(self.client.get(self.listing), self.url)
            self.assertEqual(self.client.post(self.url, confirm).status_code, 403)
            editor.user_permissions.add(Permission.objects.get(codename="change_case"))
            self.apply("closure", self.case)
            self.assertEqual(self.case.history.first().actor, editor.username)
