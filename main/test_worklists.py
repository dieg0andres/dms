from datetime import timedelta

from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .certified_mail import EASTERN
from .lifecycle import Stage
from .models import Case
from .test_demands import DemandFixtures


@override_settings(DEBUG=True)
class WorklistTests(DemandFixtures, TestCase):
    listing = reverse("case_list")

    def add(self, stage, age):
        stamp = timezone.now() - timedelta(days=age)
        case = Case.objects.create(
            provider=self.case.provider, insurance_company=self.insurer, claim_number="012-A",
            patient_first_name="Sam", patient_last_name="Example", date_of_loss="2026-01-01",
            policyholder_is_patient=True,
            service_start="2026-01-02", service_end="2026-01-03", provider_charge=100, amount_paid=0,
        )
        changes = {}
        if stage == Stage.PRE:
            changes["created_at"] = stamp
        else:
            days = age + 35 if stage == Stage.DUE else age
            changes["psd_sent_date"] = timezone.localdate(timezone=EASTERN) - timedelta(days=days)
        if stage == Stage.RECEIVED:
            case.correspondence.create(
                sender="insurer", sender_name="EXM", channel="mail", payment_included=False, psd_response=True,
            )
            case.correspondence.update(received_at=stamp)
        if stage in Case.Recommendation.values:
            changes.update(recommendation=stage, recommended_at=stamp)
        Case.objects.filter(pk=case.pk).update(**changes)
        return case

    def test_private_worklists_include_zero_and_reconcile_with_active_count(self):
        self.case.close(actor=None, reason=None, other_reason="Done", comment="")
        with self.assertNumQueries(5):
            dashboard = self.client.get("/")
        self.assertEqual(dashboard.context["active_count"], 0)
        self.assertContains(dashboard, '<span class="worklist-count">0</span>', count=7, html=True)
        public = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.1").get("/")
        self.assertNotContains(public, "Case worklists")
        self.assertNotContains(public, "?stage=")
        closed = self.client.get(self.listing, {"status": "closed"})
        self.assertContains(closed, '<td data-label="Stage">—</td>', html=True)
        for stage in Stage:
            recent = self.add(stage, 1)
            oldest = self.add(stage, 4)
            response = self.client.get(self.listing, {"stage": stage})
            self.assertEqual(list(response.context["page"]), [oldest, recent])
            self.assertContains(response, f'Stage</strong> · {stage.label}')
            self.assertContains(response, f'class="case-stage stage-{stage}"', count=2)
            self.assertContains(response, 'name="order" value="stage"')
        dashboard = self.client.get("/")
        self.assertEqual(dashboard.context["active_count"], 14)
        self.assertContains(dashboard, '<span class="worklist-count">2</span>', count=7, html=True)
        for stage in Stage:
            self.assertContains(dashboard, f'href="{self.listing}?stage={stage}"')

    def test_stage_filter_multiselect_sort_clear_and_invalid_input(self):
        due = self.add(Stage.DUE, 6)
        waiting = self.add(Stage.WAITING, 5)
        response = self.client.get(self.listing)
        self.assertEqual(list(response.context["page"]), [waiting, due, self.case])
        data = {"stage": ["waiting", "due"], "sort": "stage"}
        filtered = self.client.post(self.listing, data)
        self.assertEqual(list(filtered.context["page"]), [waiting, due])
        self.assertContains(filtered, "Stage</strong> · 2 stages")
        descending = self.client.post(self.listing, {**data, "sort": "-stage"})
        self.assertEqual(list(descending.context["page"]), [due, waiting])
        cleared = self.client.post(self.listing, {**data, "clear": "stage"})
        self.assertEqual(list(cleared.context["page"]), [self.case, waiting, due])
        invalid = self.client.post(self.listing, {"stage": ["due", "bad"]})
        self.assertContains(invalid, "Check your filters")
        self.assertFalse(invalid.context["page"])

    def test_worklist_order_survives_paging_and_can_be_overridden(self):
        newest = self.add(Stage.DUE, 0)
        for age in range(1, 101):
            self.add(Stage.DUE, age)
        first = self.client.get(self.listing, {"stage": "due"})
        self.assertEqual(len(first.context["page"]), 100)
        self.assertNotIn(newest, first.context["page"])
        for order in ("stage", "-stage"):
            page = self.client.post(self.listing, {"stage": ["due"], "order": order, "page": 2})
            self.assertEqual(list(page.context["page"]), [newest])
            self.assertContains(page, "35 days")
        changed = self.client.post(self.listing, {"stage": ["due"], "order": "stage", "sort": "-sent"})
        self.assertEqual(changed.context["page"][0], newest)

    def test_reversing_stage_keeps_oldest_first_and_same_day_ties_stable(self):
        recent = self.add(Stage.WAITING, 1)
        waiting = [self.add(Stage.WAITING, 8), self.add(Stage.WAITING, 8), recent]
        due = [self.add(Stage.DUE, 5), self.add(Stage.DUE, 2)]
        for order, expected in (("stage", waiting + due), ("-stage", due + waiting)):
            with self.subTest(order=order):
                response = self.client.post(self.listing, {"stage": ["waiting", "due"], "sort": order})
                self.assertEqual(list(response.context["page"]), expected)
