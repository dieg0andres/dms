from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .case_sending import mark_sent, review_sending
from .certified_mail import EASTERN, add_numbers, available_labels, change_mailing, resolve_label
from .demands import delete_letter, generate_letter
from .lifecycle import apply_recommendations, review_recommendations, with_stages
from .models import Case, CaseConflict, CertifiedMail, DemandLetter
from .test_case_printing import pdf_bytes
from .test_case_sending import CaseSelectionFixtures


@override_settings(DEBUG=True)
class ResendTests(CaseSelectionFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate(timezone=EASTERN)
        self.old = self.today - timedelta(days=50)
        self.original = self.case.mailing
        self.original_id = self.original.pk
        add_numbers("1000000000000000000001\n1000000000000000000002\n1000000000000000000003")

    def fresh(self, case):
        return with_stages(Case.objects.with_envelopes()).get(pk=case.pk)

    def first_send(self):
        self.case.refresh_from_db()
        self.case.psd_sent_date = self.old
        self.case.save(mailing_revision=self.case.mailing.revision, confirm_shared=True)
        self.case.refresh_from_db()

    def recommend(self, action, *cases, decisions=None):
        selection = {case.pk for case in cases}
        review = review_recommendations(selection, action)
        return apply_recommendations(selection, action, review["revision"], None, decisions or {})

    def prepare(self, case, shared=None, generate=True):
        self.recommend("resend", case)
        if shared:
            shared.refresh_from_db()
        change_mailing(case.pk, "share" if shared else "new", str(self.insurer.pk),
                       shared.mailing.revision if shared else "")
        case.refresh_from_db()
        if generate:
            return generate_letter(case.pk, self.version)

    def manual(self, case, sent="", **extra):
        case.refresh_from_db()
        data = {
            "provider": case.provider_id, "insurance_company": case.insurance_company_id,
            "patient_first_name": "Jamie", "patient_last_name": "Doe", "policyholder_is_patient": "on",
            "claim_number": "010-AA", "date_of_loss": "2026-01-01", "service_start": "2026-01-02",
            "service_end": "2026-01-03", "provider_charge": "12400.00", "amount_paid": "100.22",
            "mailing_revision": case.mailing.revision, "psd_sent_date": sent, **extra,
        }
        return self.client.post(reverse("case_edit", args=[case.pk]), data, follow=True)

    def test_two_resends_preserve_original_no_clock_reset_until_actually_mailed(self):
        self.first_send()
        self.recommend("resend", self.case)
        with self.assertRaises(CaseConflict):
            generate_letter(self.case.pk, self.version)
        self.prepare(self.case, generate=False)
        self.assertEqual(self.case.psd_sent_date, self.old)
        with self.assertRaises(CaseConflict):
            review_sending({self.case.pk})
        replacement = generate_letter(self.case.pk, self.version)
        self.assertNotEqual(replacement.tracking_number, self.letter.tracking_number)
        self.assertFalse(available_labels().filter(pk=self.original_id).exists())
        self.assertEqual(self.fresh(self.case).stage, "resend")
        self.assertContains(self.manual(self.case), "Case updated")
        self.assertEqual(self.fresh(self.case).psd_sent_date, self.old)
        self.assertContains(self.manual(self.case, self.today), "Case updated")
        case = self.fresh(self.case)
        self.assertEqual((case.days_waiting, case.stage, case.preparing_resend), (0, "waiting", False))
        self.assertEqual(case.deliveries.count(), 2)
        self.assertEqual(case.deliveries.first().letter_id, replacement.pk)
        self.prepare(case)
        review = review_sending({case.pk})
        mark_sent({case.pk}, review["revision"], False)
        self.assertEqual(case.deliveries.count(), 3)
        self.assertEqual(case.deliveries.last().sent_date, self.old)
        self.assertEqual(len(set(case.deliveries.values_list("mailing_id", flat=True))), 3)
        self.assertEqual(self.fresh(case).stage, "waiting")
        self.assertContains(self.client.get(self.detail), "Resend 2")
        self.assertNotContains(self.client.get(self.detail), reverse("demand_delete", args=[case.pk, replacement.pk]))
        self.assertTrue(self.letter.file.storage.exists(self.letter.file.name))

    def test_old_generate_form_cannot_use_sent_or_reassigned_number(self):
        self.first_send()
        self.prepare(self.case, generate=False)
        case = self.fresh(self.case)
        form = {"version": self.version, "generation_revision": case.generation_revision}
        replacement_id = case.mailing_id
        self.assertContains(self.client.get(self.detail), f'value="{case.generation_revision}"')
        self.recommend("remove", case, decisions={case.mailing_id: "available"})
        for data in (form, {"version": self.version}):
            self.assertContains(self.client.post(self.generate_url, data, follow=True), "Reload the case")
        self.assertEqual(self.fresh(case).mailing_id, self.original_id)
        self.prepare(case, generate=False)
        self.assertEqual(case.mailing_id, replacement_id)
        self.assertContains(self.client.post(self.generate_url, form, follow=True), "Reload the case")
        self.assertEqual(case.demand_letters.count(), 1)
        form["generation_revision"] = self.fresh(case).generation_revision
        self.assertContains(self.client.post(self.generate_url, form, follow=True), "Demand letter saved")
        self.assertEqual(case.demand_letters.latest("pk").tracking_number, case.tracking_number)

    def test_reused_label_links_only_the_new_uncanceled_letter(self):
        self.first_send()
        canceled = self.prepare(self.case)
        self.recommend("remove", self.case, decisions={self.case.mailing_id: "available"})
        replacement = self.prepare(self.case)
        self.assertEqual(replacement.tracking_number, canceled.tracking_number)
        self.assertContains(self.manual(self.case, self.today), "Case updated")
        self.assertEqual(self.case.deliveries.first().letter_id, replacement.pk)
        canceled.refresh_from_db()
        self.assertIsNotNone(canceled.canceled_at)

    def test_first_mailing_tracks_letter_versions_independently_of_unrelated_edits(self):
        revision = self.fresh(self.case).mailing.revision
        self.assertContains(self.manual(self.case, comments="Follow up"), "Case updated")
        self.assertEqual(self.fresh(self.case).mailing.revision, revision)
        generate_letter(self.case.pk, self.version)
        result = self.manual(self.case, self.today, mailing_revision=revision)
        self.assertContains(result, "The envelope changed")
        self.assertFalse(self.case.deliveries.exists())

    def test_manual_send_requires_another_review_if_a_shared_letter_changes(self):
        sibling = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(sibling, shared=self.case)
        revision = self.fresh(self.case).mailing.revision
        generated = generate_letter(sibling.pk, self.version)
        result = self.manual(self.case, self.today, mailing_revision=revision, confirm_shared="yes")
        self.assertContains(result, "The envelope changed")
        for case in (self.case, sibling):
            self.assertTrue(self.fresh(case).preparing_resend)
            self.assertEqual(case.deliveries.count(), 1)
        revision = self.fresh(self.case).mailing.revision
        delete_letter(generated)
        result = self.manual(self.case, self.today, mailing_revision=revision, confirm_shared="yes")
        self.assertContains(result, "The envelope changed")
        self.assertContains(self.manual(self.case, self.today, confirm_shared="yes"), "Case updated")
        self.assertEqual(self.case.deliveries.count(), 2)

    def test_ambiguous_saved_versions_are_not_guessed_in_mailing_history(self):
        self.first_send()
        self.prepare(self.case)
        generate_letter(self.case.pk, self.version)
        review = review_sending([self.case.pk])
        mark_sent([self.case.pk], review["revision"], False)
        latest, original = self.case.deliveries.all()
        self.assertIsNone(latest.letter_id)
        self.assertEqual(latest.tracking_number, self.case.tracking_number)
        self.assertEqual(original.letter_id, self.letter.pk)
        self.assertEqual(self.case.demand_letters.count(), 3)
        self.assertContains(self.client.get(self.detail), "Letter version unconfirmed", count=1)

    def test_bulk_cancellation_rechecks_generated_letters_before_releasing_labels(self):
        second = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(second)
        url = reverse("bulk_recommendations")
        data = {"recommendation": "remove", "selected": [self.case.pk, second.pk]}
        preview = self.client.post(url, data).context["review"]
        decisions = {f"label_{label.pk}": "available" for label in preview["labels"]}
        fresh = generate_letter(second.pk, self.version)
        result = self.client.post(url, {**data, **decisions, "confirm": preview["revision"]})
        self.assertEqual(result.status_code, 409)
        for case in (self.case, second):
            self.assertTrue(self.fresh(case).preparing_resend)
            self.assertFalse(available_labels().filter(pk=case.mailing_id).exists())
        fresh.refresh_from_db()
        self.assertIsNone(fresh.canceled_at)
        updated = self.client.post(url, data).context["review"]
        result = self.client.post(url, {**data, **decisions, "confirm": updated["revision"]})
        self.assertEqual(result.status_code, 204)
        fresh.refresh_from_db()
        self.assertIsNotNone(fresh.canceled_at)

    def test_individual_print_rechecks_response_and_cancel_but_preserves_downloads(self):
        self.first_send()
        replacement = self.prepare(self.case)
        url = reverse("demand_pdf", args=[self.case.pk, replacement.pk])
        original = reverse("demand_pdf", args=[self.case.pk, self.letter.pk])
        printing = {"HTTP_ACCEPT": "application/pdf, application/json"}

        def reply_during_conversion(letter):
            self.case.correspondence.create(
                sender="insurer", sender_name="EXM", channel="mail", psd_response=True, payment_included=False,
            )
            return b"prepared"

        with patch("main.demand_views.letter_pdf", side_effect=reply_during_conversion):
            self.assertEqual(self.client.get(url, **printing).status_code, 409)
        with patch("main.demand_views.letter_pdf", return_value=b"saved") as render:
            blocked = self.client.get(url, **printing)
            self.assertEqual(blocked.status_code, 409)
            self.assertIn("error", blocked.json())
            render.assert_not_called()
            self.assertEqual(self.client.get(original, **printing).content, b"saved")
            self.assertEqual(self.client.get(url).content, b"saved")
            self.recommend("remove", self.case)
            self.assertEqual(self.client.get(url, **printing).status_code, 409)
            self.assertEqual(self.client.get(url).content, b"saved")
        self.assertEqual(self.case.deliveries.count(), 1)

    def test_batch_print_rechecks_shared_response_after_pdf_conversion(self):
        other = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(other, shared=self.case)

        def reply_during_conversion(letter):
            self.case.correspondence.create(
                sender="insurer", sender_name="EXM", channel="mail", psd_response=True, payment_included=False,
            )
            return pdf_bytes(612)

        with patch("main.case_printing.letter_pdf", side_effect=reply_during_conversion):
            result = self.client.post(self.listing, {"print_psds": "yes", "selected": other.pk})
        self.assertEqual(result.status_code, 409)
        self.assertIn(self.case.case_number, result.json()["error"])
        self.assertIn("A PSD response blocks this resend", result.json()["error"])
        self.assertEqual(other.deliveries.count(), 1)

    def test_late_response_blocks_generation_print_and_send_then_cancel_returns_to_received(self):
        self.first_send()
        letter = self.prepare(self.case)
        label = self.case.mailing
        review = review_sending({self.case.pk})
        response = self.client.post(reverse("case_correspondence", args=[self.case.pk]), {
            "sender": f"insurer:{self.insurer.pk}", "payment_included": "no", "channel": "mail",
            "correspondence_date": self.old, "psd_response": "on",
        })
        self.assertEqual(response.status_code, 200)
        case = self.fresh(self.case)
        self.assertEqual(case.stage, "resend")
        self.assertContains(self.client.get(self.detail), "Resend blocked")
        with self.assertRaises(CaseConflict):
            generate_letter(case.pk, self.version)
        with self.assertRaises(CaseConflict):
            mark_sent({case.pk}, review["revision"], False)
        self.assertEqual(self.client.post(self.listing, {"print_psds": "yes", "selected": case.pk}).status_code, 409)
        result = self.client.post(reverse("case_recommend", args=[case.pk]), {
            "state": case.updated_at.isoformat(), "action": "remove", "envelope": case.mailing.revision,
            f"label_{label.pk}": "pending",
        }, follow=True)
        self.assertContains(result, "Not sent")
        case = self.fresh(case)
        self.assertEqual((case.mailing_id, case.psd_sent_date, case.stage), (self.original_id, self.old, "received"))
        self.assertTrue(DemandLetter.objects.get(pk=letter.pk).canceled_at)
        label.refresh_from_db()
        self.assertEqual(label.status, "Pending review")
        self.assertNotIn(label, available_labels())
        resolve_label(label.pk, "available")
        self.assertIn(label, available_labels())

    def test_late_response_identifies_the_case_even_when_only_its_envelope_partner_is_selected(self):
        other = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(other, shared=self.case)
        data = {"selected": [other.pk, self.case.pk]}
        review = self.client.post(self.listing, {**data, "review_sent": "yes"})
        revision = review.context["review"]["revision"]
        response = self.client.post(reverse("case_correspondence", args=[self.case.pk]), {
            "sender": f"insurer:{self.insurer.pk}", "payment_included": "no", "channel": "mail",
            "correspondence_date": self.today, "psd_response": "on",
        })
        self.assertEqual(response.status_code, 200)
        warning = f"{self.case.patient_name} ({self.case.case_number}) — A PSD response blocks this resend."
        result = self.client.post(self.listing, {**data, "confirm_sent": revision})
        self.assertContains(result, warning + " Review the recommendation. No sent dates were saved.")
        self.assertNotIn("messages", result.cookies)
        self.assertContains(result, f'data-mail-blocker="{warning}', count=2)
        for selected in [self.case, other]:
            result = self.client.post(self.listing, {"selected": selected.pk, "print_psds": "yes"})
            self.assertEqual(result.status_code, 409)
            self.assertEqual(result.json()["error"], warning + " Review the recommendation.")
            self.assertEqual(self.fresh(selected).psd_sent_date, self.old)
            self.assertEqual(selected.deliveries.count(), 1)
        self.recommend("remove", self.case)
        self.assertEqual(self.fresh(self.case).stage, "received")
        self.assertEqual(review_sending([other.pk])["total"], 1)

    def test_shared_cancellation_keeps_sibling_eligible_and_old_history(self):
        other = self.another(shared=True)
        self.first_send()
        canceled = self.prepare(self.case)
        sent = self.prepare(other, shared=self.case)
        self.assertEqual(self.fresh(other).mailing_id, self.case.mailing_id)
        review = review_recommendations({self.case.pk}, "closure")
        self.assertEqual(review["labels"], [])
        self.recommend("closure", self.case)
        canceled.refresh_from_db()
        self.assertIsNotNone(canceled.canceled_at)
        self.assertEqual(self.fresh(self.case).mailing_id, self.original_id)
        self.assertEqual(self.fresh(other).mailing.status, "Assigned")
        approved = review_sending({other.pk})
        self.assertEqual(approved["total"], 1)
        mark_sent({other.pk}, approved["revision"], False)
        self.assertEqual(self.fresh(other).deliveries.first().letter_id, sent.pk)
        self.assertEqual(self.fresh(self.case).psd_sent_date, self.old)
        self.assertEqual(self.fresh(self.case).stage, "closure")
        changed = self.old - timedelta(days=1)
        self.assertContains(self.manual(self.case, changed), "Confirm the sent date")
        self.manual(self.case, changed, confirm_shared="yes")
        self.assertEqual(self.fresh(other).psd_sent_date, self.today)
        self.assertEqual(self.fresh(other).deliveries.last().sent_date, changed)

    def test_shared_date_correction_uses_the_original_envelope_even_after_a_resend(self):
        other = self.another(shared=True)
        self.old = date(2026, 11, 23)
        self.first_send()
        replacement = self.prepare(other)
        review = review_sending([other.pk])
        mark_sent([other.pk], review["revision"], False)
        self.assertContains(self.manual(self.case, "2026-11-24"), "Confirm the sent date")
        for case in (self.case, other):
            self.assertNotContains(self.client.get(reverse("case_detail", args=[case.pk])), "PSD sent date corrected")

        self.manual(self.case, "2026-11-24", confirm_shared="yes")
        for case in (self.case, other):
            detail = self.client.get(reverse("case_detail", args=[case.pk]))
            self.assertContains(detail, "PSD sent date corrected", count=1)
            self.assertContains(detail, "Nov 23, 2026 → Nov 24, 2026", count=1)
            event = case.history.first()
            self.assertIn(str(self.original), event.comment)
            self.assertNotIn(replacement.tracking_number, event.comment)
        self.assertEqual(self.fresh(other).psd_sent_date, self.today)
        self.assertEqual(other.deliveries.first().letter_id, replacement.pk)

    def test_each_date_correction_retains_its_own_dates_and_skips_unchanged_saves(self):
        self.old = date(2026, 12, 31)
        self.first_send()
        self.manual(self.case, "2027-01-02")
        self.manual(self.case, "2027-01-02")
        detail = self.manual(self.case, "2027-01-01")
        self.assertContains(detail, "PSD sent date corrected", count=2)
        self.assertContains(detail, "Dec 31, 2026 → Jan 2, 2027", count=1)
        self.assertContains(detail, "Jan 2, 2027 → Jan 1, 2027", count=1)
        self.assertEqual(self.case.deliveries.count(), 1)

    def test_older_correction_displays_only_the_date_that_was_recorded(self):
        original_comment = f"Sent date corrected · Dec 31, 2026 · {self.original}"
        entry = self.case.history.create(action="sent", occurred_at=timezone.now(), comment=original_comment)
        detail = self.client.get(self.detail)
        self.assertContains(detail, "PSD sent date corrected")
        self.assertContains(detail, f"Dec 31, 2026 · {self.original}")
        self.assertNotContains(detail, "→")
        entry.refresh_from_db()
        self.assertEqual(entry.comment, original_comment)

    def test_bulk_disposition_one_per_vacated_envelope_rechecks_membership(self):
        other = self.another(shared=True)
        self.first_send()
        first = self.prepare(self.case)
        initial = review_recommendations({self.case.pk}, "remove")
        label = self.case.mailing
        second = self.prepare(other, shared=self.case)
        with self.assertRaises(CaseConflict):
            apply_recommendations({self.case.pk}, "remove", initial["revision"], None, {label.pk: "available"})
        url = reverse("bulk_recommendations")
        data = {"recommendation": "remove", "selected": [self.case.pk, other.pk]}
        review = self.client.post(url, data)
        self.assertContains(review, f'name="label_{label.pk}"', count=1)
        self.assertEqual(self.client.post(url, {
            **data, "confirm": review.context["review"]["revision"], f"label_{label.pk}": "unavailable",
        }).status_code, 204)
        label.refresh_from_db()
        self.assertEqual(label.status, "Unavailable")
        self.assertNotIn(label, available_labels())
        for letter in (first, second):
            letter.refresh_from_db()
            self.assertIsNotNone(letter.canceled_at)
            self.assertEqual(self.fresh(letter.case).stage, "due")
            self.assertTrue(letter.file.storage.exists(letter.file.name))

    def test_stale_unassign_and_foreign_label_decisions_do_not_cancel_a_new_attempt(self):
        self.first_send()
        earlier = self.prepare(self.case)
        label = self.case.mailing
        revision = label.revision
        change_mailing(self.case.pk, "unassign", str(self.insurer.pk), revision, decision="available")
        change_mailing(self.case.pk, "new", str(self.insurer.pk), None)
        self.assertEqual(self.fresh(self.case).mailing_id, label.pk)
        with self.assertRaises(CaseConflict):
            change_mailing(self.case.pk, "unassign", str(self.insurer.pk), revision, decision="available")
        with self.assertRaises(CaseConflict):
            review_sending({self.case.pk})
        with self.assertRaises(CaseConflict):
            self.recommend("remove", self.case, decisions={self.original.pk: "available"})
        self.assertTrue(self.fresh(self.case).preparing_resend)
        self.assertTrue(earlier.file.storage.exists(earlier.file.name))

    def test_multiple_labels_can_be_decided_independently_in_one_bulk_confirmation(self):
        other = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(other)
        labels = [case.mailing_id for case in (self.case, other)]
        url = reverse("bulk_recommendations")
        data = {"recommendation": "suit", "selected": [self.case.pk, other.pk]}
        review = self.client.post(url, data)
        self.assertContains(review, 'class="label-decision"', count=2)
        result = self.client.post(url, {
            **data, "confirm": review.context["review"]["revision"],
            f"label_{labels[0]}": "available", f"label_{labels[1]}": "pending",
        })
        self.assertEqual(result.status_code, 204)
        self.assertTrue(available_labels().filter(pk=labels[0]).exists())
        self.assertEqual(CertifiedMail.objects.get(pk=labels[1]).status, "Pending review")
        for case in (self.case, other):
            self.assertEqual(self.fresh(case).stage, "suit")
            self.assertEqual(self.fresh(case).mailing_id, self.original_id)

    def test_close_while_preparing_removes_only_that_member(self):
        other = self.another(shared=True)
        self.first_send()
        self.prepare(self.case)
        self.prepare(other, shared=self.case)
        new_label = self.case.mailing
        self.assertContains(self.manual(self.case, action="close", reason="other", other_reason="Done"), "Case closed")
        self.assertEqual(self.fresh(self.case).history.first().previous_stage, "Resend PSD")
        self.assertEqual(self.fresh(self.case).mailing_id, self.original_id)
        self.assertEqual(self.fresh(other).mailing_id, new_label.pk)
        self.manual(other, action="close", reason="other", other_reason="Done", label_decision="available")
        self.assertIn(new_label, available_labels())
        self.assertEqual(self.fresh(other).mailing_id, self.original_id)
