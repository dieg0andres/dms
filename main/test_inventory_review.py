from datetime import date

from django.contrib.auth.models import Permission, User
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .certified_mail import available_labels
from .models import Case, CertifiedMail
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class LabelReviewTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("certified_mail")
        self.first = CertifiedMail.objects.create(number="1" * 22, disposition="pending")
        self.second = CertifiedMail.objects.create(number="2" * 22, disposition="pending")
        self.third = CertifiedMail.objects.create(number="3" * 22)

    def rows(self, status, q=""):
        return list(self.client.post(self.url, {"show_status": status, "q": q}).context["page"])

    def test_inventory_decisions_protect_the_queue_and_reject_stale_changes(self):
        self.assertEqual(self.rows("Pending review"), [self.first, self.second])
        self.assertEqual(self.rows("Available"), [self.third])
        self.assertEqual(self.rows("Unavailable"), [])
        self.assertContains(self.client.get("/"), '<span class="label-count">1</span>', html=True)
        self.assertContains(self.client.get(self.url), 'name="resolve_available"', count=2)
        self.assertContains(self.client.get(self.url), 'name="resolve_unavailable"', count=2)
        response = self.client.post(self.url, {"resolve_available": self.first.pk, "status": "Pending review",
                                               "q": self.first.number})
        self.assertEqual(response.context["query"], self.first.number)
        self.assertFalse(response.context["page"])
        self.assertEqual(list(available_labels()), [self.first, self.third])
        self.client.post(self.url, {"resolve_unavailable": self.second.pk})
        self.assertEqual(self.rows("Unavailable"), [self.second])
        self.assertEqual(self.rows("Pending review"), [])
        self.assertEqual(self.rows("Lost"), [])
        self.client.post(self.url, {"resolve_available": self.second.pk})
        self.client.post(self.url, {"resolve_unavailable": self.first.pk})
        self.client.post(self.url, {"restore": self.second.pk})
        self.assertEqual(list(available_labels()), [self.first, self.third])
        self.assertEqual(self.rows("Unavailable"), [self.second])

    def test_review_protects_permissions_and_rejects_ambiguous_posts(self):
        self.client.get(self.url, {"resolve_available": self.first.pk})
        for invalid in ({"resolve_available": [self.first.pk, self.second.pk]},
                        {"resolve_unavailable": self.first.pk, "restore": self.second.pk},
                        {"numbers": "4" * 22, "resolve_available": self.first.pk}):
            self.assertEqual(self.client.post(self.url, invalid).status_code, 400)
        reader = User.objects.create_user("reader", is_staff=True)
        reader.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(reader)
        with override_settings(DEBUG=False):
            self.assertNotContains(self.client.get(self.url), 'name="resolve_available"')
            for action in ("resolve_available", "resolve_unavailable"):
                self.assertEqual(self.client.post(self.url, {action: self.first.pk}).status_code, 403)
        self.assertEqual(self.rows("Pending review"), [self.first, self.second])

    def test_sent_label_retains_its_searchable_cases_while_replacement_is_pending(self):
        sent = date(2026, 12, 1)
        original = CertifiedMail.objects.create(number="9" * 22, sent_on=sent)
        original.deliveries.create(case=self.case, sent_date=sent)
        Case.objects.filter(pk=self.case.pk).update(
            mailing=self.third, psd_sent_date=sent, preparing_resend=True,
            recommendation="resend", recommended_at=timezone.now(),
        )
        for term in ("", self.case.case_number, self.insurer.short_name):
            self.assertEqual(self.rows("Sent", term), [original])
            self.assertEqual(self.rows("Assigned", term), [self.third])
        old = self.client.post(self.url, {"status": "Sent"})
        self.assertContains(old, self.case.case_number)
        self.assertContains(old, self.insurer.short_name)
        self.assertContains(old, "Dec 1, 2026")
        self.assertNotContains(self.client.post(self.url, {"status": "Assigned"}), "Dec 1, 2026")
        self.client.post(self.url, {"resolve_available": original.pk})
        self.client.post(self.url, {"mark_lost": original.pk})
        self.assertFalse(available_labels().exists())
        self.assertEqual(self.rows("Sent"), [original])

    def test_sent_label_counts_current_and_historical_links_to_one_case_once(self):
        sent = date(2026, 12, 1)
        Case.objects.filter(pk=self.case.pk).update(mailing=self.third, psd_sent_date=sent)
        self.third.deliveries.create(case=self.case, sent_date=sent)
        response = self.client.post(self.url, {"status": "Sent"})
        self.assertContains(response, self.case.case_number, count=1)
        self.assertFalse(self.rows("Assigned"))
