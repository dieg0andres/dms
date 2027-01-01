from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .certified_mail import EASTERN
from .lifecycle import apply_recommendations, correct_response, review_recommendations, with_stages
from .models import Case, CaseConflict
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class StageTests(DemandFixtures, TestCase):
    def read(self):
        return with_stages(Case.objects.all()).get(pk=self.case.pk)

    def sent(self, days=35):
        sent = timezone.localdate(timezone=EASTERN) - timedelta(days=days)
        Case.objects.filter(pk=self.case.pk).update(psd_sent_date=sent)

    def log(self, **fields):
        data = {"sender": f"insurer:{self.insurer.pk}", "payment_included": "no",
                "correspondence_date": "2025-12-30", "channel": "mail", **fields}
        return self.client.post(reverse("case_correspondence", args=[self.case.pk]), data)

    def recommend(self, action):
        return self.client.post(reverse("case_recommend", args=[self.case.pk]),
                                {"action": action, "state": self.read().updated_at.isoformat()}, follow=True)

    def test_calendar_boundary_eastern_midnight_and_clock_restored(self):
        self.assertEqual(self.read().stage, "pre")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 3, 25, 3, 59, tzinfo=UTC)):
            self.sent(34)
            self.assertEqual(self.read().stage, "waiting")
        with patch("django.utils.timezone.now", return_value=datetime(2026, 3, 25, 4, tzinfo=UTC)):
            self.assertEqual(self.read().stage, "due")
            self.assertContains(self.client.get(self.detail), "35 days")
            self.recommend("suit")
            self.assertEqual(self.read().stage, "suit")
            self.recommend("remove")
            self.assertEqual(self.read().stage, "due")

    def test_recommendations_close_reopen_and_prior_stage_history(self):
        self.recommend("suit")
        self.recommend("resend")
        self.assertEqual(self.read().stage, "pre")
        self.recommend("closure")
        self.assertEqual(self.read().stage, "closure")
        self.recommend("remove")
        self.assertEqual(self.read().stage, "pre")
        self.sent(1)
        self.recommend("resend")
        self.assertEqual(self.read().stage, "resend")
        self.recommend("suit")
        case = self.read()
        self.assertEqual(case.stage, "suit")
        self.assertEqual(case.history.first().previous_stage, "Resend PSD")
        case.close(actor=None, reason=None, other_reason="Done", comment="")
        closure = case.history.first()
        self.assertEqual(closure.previous_stage, "Potential suit")
        self.assertEqual(self.read().stage, "")
        case.reopen(actor=None, closure_id=closure.pk, comment="")
        self.assertEqual(self.read().stage, "waiting")
        self.assertIsNone(self.read().recommended_at)

    def test_first_received_corrections_and_late_replies_preserve_recommendation(self):
        self.sent(41)
        self.log()
        self.assertEqual(self.read().stage, "due")
        self.recommend("resend")
        first = self.log(psd_response="on").json()["entry"]
        second = self.log(psd_response="on").json()["entry"]
        entries = self.case.correspondence
        case = self.read()
        self.assertEqual(case.response_at, entries.get(pk=first).received_at)
        self.assertEqual(case.stage, "resend")
        self.assertContains(self.client.get(self.detail), "Resend blocked")
        self.recommend("remove")
        self.recommend("resend")
        self.assertEqual(self.read().stage, "received")
        state = self.read().updated_at.isoformat()
        response = self.client.post(reverse("case_response", args=[case.pk, first]),
                                    {"response": "no", "state": state})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.read().response_at, entries.get(pk=second).received_at)
        with self.assertRaises(CaseConflict):
            correct_response(case.pk, first, "yes", state, None)
        correct_response(case.pk, second, "no", self.read().updated_at.isoformat(), None)
        self.assertEqual(self.read().stage, "due")
        correct_response(case.pk, first, "yes", self.read().updated_at.isoformat(), None)
        self.assertEqual(self.read().stage, "received")
        self.assertEqual(case.history.filter(action="response").count(), 3)
        self.assertEqual(entries.get(pk=first).correspondence_date, date(2025, 12, 30))

    def test_non_insurer_never_counts_or_takes_payments_and_stale_review_fails(self):
        self.sent()
        for sender in ("other", f"provider:{self.case.provider_id}"):
            for changes in ({"psd_response": "on"}, {"payment_included": "yes"}):
                response = self.log(sender=sender, other_sender="Other", **changes)
                self.assertEqual(response.status_code, 400)
            entry = self.log(sender=sender, other_sender="Other").json()["entry"]
            with self.assertRaises(CaseConflict):
                correct_response(self.case.pk, entry, "yes", self.read().updated_at.isoformat(), None)
        selected = {self.case.pk}
        old = review_recommendations(selected, "resend")
        self.log(psd_response="on")
        with self.assertRaises(CaseConflict):
            apply_recommendations(selected, "resend", old["revision"], None, {})
        self.assertEqual(self.read().stage, "received")
