from datetime import date, datetime, timezone
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import CaseForm
from .models import Case, CertifiedMail, InsuranceCompany, MedicalServiceProvider


@override_settings(DEBUG=True)
class CaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = MedicalServiceProvider.objects.create(
            name="Harbor Clinic", short_name="HBC West", address="10 Bay Road", tax_id="012345678",
        )
        cls.insurer = InsuranceCompany.objects.create(short_name="Beacon", address="1 Main Street", contact_name="Test contact")
        cls.official = cls.insurer.names.create(name="Beacon Mutual")
        cls.other = cls.insurer.names.create(name="Alternate Insurance")
        cls.data = {
            "provider": cls.provider.pk, "insurance_company": cls.insurer.pk,
            "patient_first_name": "Jamie", "patient_last_name": "Sample", "patient_middle_name": "Alex",
            "policyholder_is_patient": "on", "claim_number": "000A-123",
            "date_of_loss": "2026-02-01", "service_start": "2026-02-02", "service_end": "2026-02-02",
            "provider_charge": "19000.00", "amount_paid": "5828.14",
        }
        form = CaseForm(cls.data)
        assert form.is_valid(), form.errors
        cls.case = form.save()
        cls.listing = reverse("case_list")
        cls.add = reverse("case_add")
        cls.detail = reverse("case_detail", args=[cls.case.pk])
        cls.edit = reverse("case_edit", args=[cls.case.pk])
        cls.admin_edit = reverse("admin:main_case_change", args=[cls.case.pk])

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")

    def test_add_prefills_four_editable_fields_from_newest_case_and_focuses_patient(self):
        office = MedicalServiceProvider.objects.create(
            name="East Clinic", short_name="East", address="30 East Street", tax_id="001234567",
        )
        insurer = InsuranceCompany.objects.create(short_name="Summit", address="1 Hill Road", contact_name="Test")
        insurer.names.create(name="Summit Insurance")
        choices = {
            "provider": office.pk, "insurance_company": insurer.pk,
            "claim_number": "000B-456", "date_of_loss": date(2026, 1, 31),
        }
        response = self.client.post(self.add, {**self.data, **choices, "comments": "Private notes"})
        self.assertRedirects(response, reverse("case_detail", args=[Case.objects.latest("pk").pk]))

        # Updating an older case should not interrupt a batch of new entries.
        self.assertRedirects(self.client.post(self.edit, {**self.data, "comments": "Updated"}), self.detail)
        form = self.client.get(self.add).context["form"]
        self.assertEqual(form.initial, choices)
        self.assertIn('value="000B-456"', str(form["claim_number"]))
        self.assertIn('value="2026-01-31"', str(form["date_of_loss"]))
        self.assertIn("autofocus", str(form["patient_first_name"]))
        self.assertNotIn("autofocus", str(form["claim_number"]))
        edit = self.client.get(self.edit).context["form"]
        self.assertEqual(edit["provider"].value(), self.provider.pk)
        self.assertEqual(edit["insurance_company"].value(), self.insurer.pk)
        self.assertEqual(edit["claim_number"].value(), self.case.claim_number)
        self.assertEqual(edit["date_of_loss"].value(), self.case.date_of_loss)

        invalid = self.client.post(self.add, {**self.data, "claim_number": ""}).context["form"]
        self.assertIn("claim_number", invalid.errors)
        self.assertEqual(invalid["claim_number"].value(), "")
        self.assertEqual(invalid["date_of_loss"].value(), self.data["date_of_loss"])
        self.assertEqual(invalid["provider"].value(), str(self.provider.pk))
        self.assertEqual(invalid["insurance_company"].value(), str(self.insurer.pk))
        self.assertEqual(self.client.get(self.add).context["form"].initial, choices)

    def test_add_skips_unavailable_choices_independently(self):
        defaults = {"claim_number": self.case.claim_number, "date_of_loss": self.case.date_of_loss}
        MedicalServiceProvider.objects.update(is_active=False)
        form = self.client.get(self.add).context["form"]
        self.assertEqual(form.initial, {**defaults, "insurance_company": self.insurer.pk})
        self.assertNotIn("autofocus", str(form["patient_first_name"]))
        MedicalServiceProvider.objects.update(is_active=True)
        InsuranceCompany.objects.update(is_active=False)
        form = self.client.get(self.add).context["form"]
        self.assertEqual(form.initial, {**defaults, "provider": self.provider.pk})
        self.assertNotIn("autofocus", str(form["patient_first_name"]))

    def test_first_case_has_no_defaults(self):
        self.case.delete()
        self.assertEqual(self.client.get(self.add).context["form"].initial, {})

    def test_save_and_add_another_is_only_for_new_cases(self):
        html = self.client.get(self.add).content.decode()
        self.assertLess(html.index(">Save case</button>"), html.index(">Save and add another</button>"))
        self.assertNotContains(self.client.get(self.edit), "Save and add another")
        self.assertRedirects(self.client.post(self.edit, {**self.data, "action": "add_another"}), self.detail)
        self.assertEqual(Case.objects.count(), 1)

    def test_save_and_add_another_carries_edited_values_and_focuses_patient_after_success(self):
        data = {**self.data, "action": "add_another", "claim_number": "000A-789", "date_of_loss": "2026-01-12"}
        invalid = self.client.post(self.add, {**data, "patient_last_name": ""})
        self.assertIn("patient_last_name", invalid.context["form"].errors)
        self.assertNotContains(invalid, "autofocus")

        fresh = self.client.post(self.add, {**data, "patient_first_name": "Taylor"}, follow=True)
        self.assertRedirects(fresh, self.add)
        self.assertContains(fresh, f"Case created · {Case.objects.latest('pk').case_number}")
        form = fresh.context["form"]
        self.assertEqual(form["claim_number"].value(), data["claim_number"])
        self.assertEqual(form["date_of_loss"].value(), date(2026, 1, 12))
        self.assertIsNone(form["patient_first_name"].value())
        self.assertIn("autofocus", str(form["patient_first_name"]))
        self.assertNotIn("autofocus", str(self.client.get(self.edit).context["form"]["patient_first_name"]))

    def test_comments_section_position_and_optional_entry(self):
        for url in (self.add, self.edit, self.detail):
            with self.subTest(url=url):
                response = self.client.get(url)
                html = response.content.decode()
                position = html.index('<section id="comments">')
                self.assertLess(html.index("<h2>Service and payment</h2>"), position)
                self.assertLess(position, html.index("<h2>Pre-suit demand</h2>"))
                if url == self.detail:
                    self.assertContains(response, "No comments yet.")
                else:
                    self.assertContains(response, '<label for="id_comments">Comments</label>', html=True)
                    self.assertContains(response, '<textarea name="comments"')
                    self.assertFalse(response.context["form"].fields["comments"].required)
        self.assertContains(self.client.get(self.admin_edit), '<textarea name="comments"')

    def test_multiline_comments_are_plain_text_and_can_be_edited_and_cleared(self):
        notes = "Called the clinic.\n\nWaiting for <ledger> & receipt."
        data = {**self.data, "patient_first_name": "Taylor", "claim_number": "TEST-456", "comments": notes}
        response = self.client.post(self.add, data, follow=True)
        new = Case.objects.get(claim_number="TEST-456")
        self.assertEqual(new.comments, notes)
        self.assertContains(response, "Called the clinic.\n\nWaiting for &lt;ledger&gt; &amp; receipt.")
        self.assertNotContains(response, "<ledger>")
        self.assertNotContains(self.client.get(self.listing), "Called the clinic.")
        self.assertNotContains(self.client.get(self.detail), "Called the clinic.")

        edit = reverse("case_edit", args=[new.pk])
        self.assertEqual(self.client.get(edit).context["form"]["comments"].value(), notes)
        for value in ("Ledger received.", ""):
            response = self.client.post(edit, {**data, "comments": value}, follow=True)
            self.assertContains(response, value or "No comments yet.")
            new.refresh_from_db()
            self.assertEqual(new.comments, value)

    def test_auto_number_and_multiple_cases_per_provider(self):
        self.assertEqual(self.case.case_number, f"DMS-{self.case.pk:06d}")
        self.assertEqual(str(self.case), self.case.case_number)
        response = self.client.post(self.add, {
            **self.data, "patient_first_name": "Taylor", "claim_number": "000B-456",
            "case_number": "FORGED", "balance": "123.45",
            "psd_generated_date": "2026-03-01", "tracking_number": "0012 3456",
        })
        self.assertEqual(self.provider.cases.count(), 2)
        new = self.insurer.cases.get(claim_number="000B-456")
        self.assertRedirects(response, reverse("case_detail", args=[new.pk]))
        self.assertNotEqual(new.case_number, self.case.case_number)
        self.assertEqual(new.case_number, f"DMS-{new.pk:06d}")
        self.assertEqual(new.balance, Decimal("4171.86"))
        self.assertEqual(new.tracking_number, "")
        self.assertIsNone(new.psd_sent_date)
        self.assertIsNone(new.psd_generated_date)

    def test_new_case_dates_allow_equality_and_reject_earlier_dates(self):
        same_day = {
            **self.data, "patient_first_name": "Taylor", "service_start": "2026-02-01", "service_end": "2026-02-01",
        }
        for url, action in ((self.add, ""), (self.add, "add_another"), (reverse("admin:main_case_add"), "")):
            for field, value in (("service_start", "2026-01-31"), ("service_end", "2026-01-31")):
                with self.subTest(url=url, action=action, field=field):
                    result = self.client.post(url, {**same_day, field: value, "action": action})
                    self.assertContains(result, "on or after")
                    if url == self.add:
                        self.assertIn(field, result.context["form"].errors)
        self.assertEqual(Case.objects.count(), 1)
        self.assertEqual(self.client.post(self.add, same_day).status_code, 302)
        saved = Case.objects.latest("pk")
        self.assertEqual(saved.date_of_loss, saved.service_start)
        self.assertEqual(saved.service_start, saved.service_end)

    def test_direct_create_checks_dates_and_older_cases_allow_unrelated_edits(self):
        new = CaseForm(self.data).save(commit=False)
        new.service_start = "2026-01-31"
        with self.assertRaisesMessage(ValidationError, "on or after the date of loss"):
            new.save()
        self.assertEqual(Case.objects.count(), 1)
        Case.objects.update(service_start="2026-01-31")
        result = self.client.post(self.edit, {**self.data, "service_start": "2026-01-31", "comments": "Older case"})
        self.assertRedirects(result, self.detail)
        self.case.refresh_from_db()
        self.assertEqual(self.case.comments, "Older case")

    def test_cannot_enter_sent_date_on_creation_or_before_assignment(self):
        data = {**self.data, "psd_sent_date": "2026-03-03", "psd_generated_date": "2026-03-01"}
        for url in (self.add, self.edit, reverse("admin:main_case_add"), self.admin_edit):
            self.assertNotContains(self.client.get(url), 'name="psd_sent_date"')
        for url in (self.add, self.edit):
            response = self.client.post(url, data)
            self.assertIn("psd_sent_date", response.context["form"].errors)
        self.assertEqual(Case.objects.count(), 1)
        self.client.post(self.admin_edit, data)
        self.client.post(reverse("admin:main_case_add"), data)
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_names_dates_and_links_follow_the_directory(self):
        detail = self.client.get(self.detail)
        self.assertContains(detail, f'href="{reverse("provider_edit", args=[self.provider.pk])}">HBC West</a>')
        self.assertContains(detail, "Jamie Alex Sample", count=2)
        self.assertContains(detail, "$4,171.86")
        self.assertContains(detail, "000A-123")
        self.assertContains(detail, "Pre-suit demand generated date")
        self.assertContains(detail, "Pre-suit demand sent date")
        self.assertIsNone(self.case.psd_sent_date)
        self.assertIsNone(self.case.psd_generated_date)
        for url in (self.detail, self.edit, self.listing, self.add, self.admin_edit):
            response = self.client.get(url)
            self.assertContains(response, self.insurer.short_name)
            for private in (self.provider.name, self.provider.address, self.provider.tax_id, self.insurer.address,
                            self.official.name, self.other.name):
                self.assertNotContains(response, private)
        self.insurer.short_name = "BCN"
        self.insurer.save()
        for url in (self.detail, self.edit, self.listing, self.admin_edit):
            response = self.client.get(url)
            self.assertContains(response, "BCN")
            self.assertNotContains(response, "Beacon")

    def test_same_named_offices_disambiguated_only_during_selection(self):
        other = MedicalServiceProvider.objects.create(
            name="East Clinic", short_name=self.provider.short_name, address="30 East Street", tax_id=self.provider.tax_id,
        )
        form = self.client.get(self.add)
        self.assertContains(form, self.provider.address)
        self.assertContains(form, other.address)
        self.assertNotContains(form, self.provider.tax_id)
        self.assertNotContains(self.client.get(self.detail), self.provider.address)

    def test_same_patient_tracks_corrections_and_separate_policyholder_can_replace_it(self):
        old_number = self.case.case_number
        Case.objects.filter(pk=self.case.pk).update(psd_generated_date=date(2026, 2, 10))
        response = self.client.post(self.edit, {
            **self.data, "patient_last_name": "Example", "policyholder_last_name": "Stale",
            "service_end": "2026-02-05", "psd_generated_date": "2026-02-18",
        })
        self.assertRedirects(response, self.detail)
        self.case.refresh_from_db()
        self.assertEqual(self.case.policyholder_name, "Jamie Alex Example")
        self.assertEqual(self.case.policyholder_last_name, "")
        self.assertEqual(self.case.case_number, old_number)
        self.assertEqual(self.case.service_end, date(2026, 2, 5))
        self.assertEqual(self.case.psd_generated_date, date(2026, 2, 10))
        response = self.client.post(self.edit, {
            **self.data, "patient_middle_name": "", "policyholder_is_patient": "",
            "policyholder_first_name": "Lee", "policyholder_middle_name": "A.",
            "policyholder_last_name": "Demo",
        })
        self.assertRedirects(response, self.detail)
        self.case.refresh_from_db()
        self.assertEqual(self.case.patient_name, "Jamie Sample")
        self.assertEqual(self.case.policyholder_name, "Lee A. Demo")

    def test_balance_uses_cents_cap_and_zero_floor(self):
        for billed, paid, expected in (
            ("19000", "5828.14", "4171.86"), ("7455", "2410.40", "5044.60"),
            ("19000", "10000.01", "0"), ("50", "100", "0"), ("9999.99", "9999.98", "0.01"),
        ):
            with self.subTest(billed=billed, paid=paid):
                case = Case(provider_charge=Decimal(billed), amount_paid=Decimal(paid))
                self.assertEqual(case.balance, Decimal(expected))

    def test_reject_invalid_cases_without_saving(self):
        unnamed = InsuranceCompany.objects.create(short_name="ABC", address="1 Test Ave", contact_name="Taylor")
        for field, value in (
            ("provider", ""), ("insurance_company", ""), ("insurance_company", unnamed.pk),
            ("service_end", "2026-02-01"), ("service_start", ""), ("patient_last_name", ""),
            ("claim_number", " "), ("date_of_loss", ""), ("amount_paid", "-1"),
            ("provider_charge", "-0.01"), ("amount_paid", "12.111"),
        ):
            with self.subTest(field=field, value=value):
                response = self.client.post(self.add, {**self.data, field: value})
                self.assertIn(field, response.context["form"].errors)
        response = self.client.post(self.add, {**self.data, "policyholder_is_patient": ""})
        self.assertIn("policyholder_first_name", response.context["form"].errors)
        self.assertIn("policyholder_last_name", response.context["form"].errors)
        self.assertEqual(Case.objects.count(), 1)
        for updates in ({"provider_charge": -1}, {"service_end": date(2026, 1, 1)}, {"policyholder_is_patient": False}):
            with self.assertRaises(IntegrityError), transaction.atomic():
                Case.objects.update(**updates)

    def test_protected_directories_do_not_disclose_cases_on_delete(self):
        for route, model, obj in (
            ("provider_delete", "medicalserviceprovider", self.provider),
            ("insurance_company_delete", "insurancecompany", self.insurer),
        ):
            result = self.client.post(reverse(route, args=[obj.pk]), follow=True)
            self.assertContains(result, "cannot be deleted")
            self.assertNotContains(result, "Jamie")
            self.assertNotContains(result, self.case.case_number)
            admin = self.client.post(reverse(f"admin:main_{model}_delete", args=[obj.pk]), {"post": "yes"})
            self.assertNotContains(admin, "Jamie")
            obj.refresh_from_db()
        self.assertEqual(self.insurer.names.count(), 2)
        self.assertEqual(Case.objects.count(), 1)

    def test_summary_opens_the_case_by_patient_with_status_in_the_same_cell(self):
        result = self.client.get(self.listing)
        self.assertNotContains(result, self.case.case_name)
        self.assertNotContains(result, self.case.case_number)
        self.assertNotContains(result, 'name="reference"')
        self.assertContains(result, f'<th scope="row"><a href="{self.detail}">Jamie Alex Sample</a>'
                                    '<span class="case-status active">Active</span></th>', html=True)
        self.assertContains(result, f'href="{reverse("provider_edit", args=[self.provider.pk])}">HBC West</a>')
        self.assertContains(result, '<td data-label="Date of loss">Feb 1, 2026</td>', html=True)
        self.assertEqual([column["label"] for column in result.context["columns"]], [
            "Patient", "Provider", "Insurance company", "Date of loss", "Date created",
            "Tracking", "PSD generated", "PSD sent", "Stage", "Remaining balance",
        ])
        self.assertContains(result, '<td data-label="Remaining balance">$4,171.86</td>', html=True)
        self.assertContains(result, 'name="sort"', count=10)
        self.assertContains(result, 'name="table-filters"', count=10)
        self.case.close(actor=None, reason=None, other_reason="Complete", comment="")
        closed = self.client.post(self.listing, {"status": "closed"})
        self.assertContains(closed, f'<th scope="row"><a href="{self.detail}">Jamie Alex Sample</a>'
                                    '<span class="case-status closed">Closed</span></th>', html=True)

    def test_summary_shows_current_tracking_assignment_and_independent_demand_dates(self):
        Case.objects.update(previous_tracking_number="Old manual number")
        empty = self.client.get(self.listing)
        self.assertContains(empty, "<title>No certified mail tracking number assigned</title>")
        self.assertNotContains(empty, "Old manual number")
        self.assertContains(empty, '<td data-label="PSD generated"></td>', html=True)
        self.assertContains(empty, '<td data-label="PSD sent"></td>', html=True)

        label = CertifiedMail.objects.create(number="0" * 22)
        Case.objects.update(mailing=label, psd_generated_date=date(2026, 3, 1))
        generated = self.client.get(self.listing)
        self.assertContains(generated, "<title>Certified mail tracking number assigned</title>")
        self.assertNotContains(generated, str(label))
        self.assertContains(generated, '<td data-label="PSD generated">Mar 1, 2026</td>', html=True)
        self.assertContains(generated, '<td data-label="PSD sent"></td>', html=True)

        Case.objects.update(psd_generated_date=None, psd_sent_date=date(2026, 3, 2))
        sent = self.client.get(self.listing)
        self.assertContains(sent, "<title>Certified mail tracking number assigned</title>")
        self.assertContains(sent, '<td data-label="PSD generated"></td>', html=True)
        self.assertContains(sent, '<td data-label="PSD sent">Mar 2, 2026</td>', html=True)

    def test_filter_cases_by_tracking_and_demand_dates(self):
        label = CertifiedMail.objects.create(number="0" * 22)
        Case.objects.update(mailing=label, psd_generated_date=date(2026, 3, 1))
        shared = CaseForm(self.data).save()
        Case.objects.filter(pk=shared.pk).update(mailing=label)
        sent = CaseForm(self.data).save()
        # Historical sent case with no linked label.
        Case.objects.filter(pk=sent.pk).update(psd_sent_date="2026-03-02")
        filters = {"tracking": "yes", "generated": "yes", "sent": "no"}
        result = self.client.post(self.listing, filters)
        self.assertEqual(list(result.context["page"]), [self.case])
        self.assertContains(result, "Tracking</strong> · Assigned")
        self.assertContains(result, "PSD sent</strong> · No")
        cleared = self.client.post(self.listing, {**filters, "clear": "generated"})
        self.assertCountEqual(cleared.context["page"], [self.case, shared])
        self.assertContains(cleared, "<title>Certified mail tracking number assigned</title>", count=2)
        opposite = self.client.post(self.listing, {"tracking": "no", "generated": "no", "sent": "yes"})
        self.assertEqual(list(opposite.context["page"]), [sent])

    def test_case_name_tracks_saved_corrections_without_renumbering(self):
        original = self.case.case_number
        self.assertEqual(self.case.case_name, "HBC West - Sample - 01FEB26")
        invalid = self.client.post(self.edit, {**self.data, "patient_last_name": "Draft", "provider_charge": ""})
        self.assertContains(invalid, "<h1>Edit HBC West - Sample - 01FEB26 ")
        self.provider.short_name = "West - Coast"
        self.provider.save()
        self.assertContains(self.client.get(self.detail), "<h1>West - Coast - Sample - 01FEB26 ")
        self.assertRedirects(self.client.post(self.edit, {
            **self.data, "patient_last_name": "de la Cruz-García", "date_of_loss": "2024-02-29",
        }), self.detail)
        self.case.refresh_from_db()
        self.assertEqual(self.case.case_number, original)
        self.assertEqual(self.case.case_name, "West - Coast - de la Cruz-García - 29FEB24")
        result = self.client.post(self.listing, {"q": self.case.case_name})
        self.assertEqual(list(result.context["page"]), [self.case])
        for url, prefix in ((self.detail, ""), (self.edit, "Edit ")):
            response = self.client.get(url)
            self.assertContains(response, f"<h1>{prefix}{self.case.case_name} ")
            self.assertContains(response, f"{original} · Created ")
            self.assertNotIn("García", response.content.decode().split("</title>")[0])
        for url in (self.admin_edit, reverse("admin:main_case_changelist"), reverse("admin:main_casehistory_changelist")):
            self.assertContains(self.client.get(url), self.case.case_name)

    def test_duplicate_names_remain_separate_and_searchable(self):
        other = CaseForm({**self.data, "patient_first_name": "Robin"}).save()
        CaseForm({**self.data, "date_of_loss": "2025-02-01"}).save()
        for query in (other.case_name, "01feb26", "Sample 01FEB26"):
            result = self.client.post(self.listing, {"q": query})
            self.assertCountEqual(result.context["page"], [self.case, other])
            for case in (self.case, other):
                url = reverse("case_detail", args=[case.pk])
                self.assertContains(result, f'<a href="{url}">{case.patient_name}</a>', html=True)
        result = self.client.post(self.listing, {"q": other.case_number})
        self.assertEqual(list(result.context["page"]), [other])

    def test_case_search_and_pagination_use_short_name(self):
        for term in ("Jamie Sample", "Sample", "000A", self.case.case_number, "Harbor", "HBC", "Beacon"):
            result = self.client.post(self.listing, {"q": term})
            self.assertContains(result, f'href="{self.detail}"')
            self.assertIn("no-store", result["Cache-Control"])
        self.assertNotContains(self.client.post(self.listing, {"q": "Alternate"}), f'href="{self.detail}"')
        for _ in range(100):
            CaseForm(self.data).save()
        first = self.client.post(self.listing, {"q": "Jamie"})
        self.assertEqual(len(first.context["page"]), 100)
        self.assertContains(first, "Page 1 of 2")
        second = self.client.post(self.listing, {"q": "Jamie", "page": 2})
        self.assertEqual(len(second.context["page"]), 1)
        self.assertContains(second, f'href="{self.detail}"')

    def test_all_summary_columns_sort_both_ways_before_pagination(self):
        provider = MedicalServiceProvider.objects.create(name="AAA", short_name="Zebra", address="Road", tax_id="001234567")
        insurer = InsuranceCompany.objects.create(short_name="alpha", address="Street", contact_name="Test")
        insurer.names.create(name="Alpha Co")
        other = CaseForm({
            **self.data, "patient_first_name": "abby", "provider": provider.pk, "insurance_company": insurer.pk,
            "date_of_loss": "2026-02-10", "service_start": "2026-02-11", "service_end": "2026-02-11",
            "provider_charge": "9100", "amount_paid": "20",
        }).save()
        Case.objects.filter(pk=self.case.pk).update(
            mailing=CertifiedMail.objects.create(number="0" * 22),
            psd_generated_date=date(2026, 3, 1), psd_sent_date=date(2026, 3, 2),
        )
        for key, first in (("patient", other), ("provider", self.case), ("insurer", other),
                           ("loss", self.case), ("created", self.case), ("tracking", other),
                           ("generated", other), ("sent", other), ("stage", other), ("balance", self.case)):
            with self.subTest(key=key):
                ascending = self.client.post(self.listing, {"sort": key})
                rows = list(ascending.context["page"])
                self.assertEqual(rows[0], first)
                self.assertContains(ascending, 'aria-sort="ascending"', count=1)
                self.assertContains(ascending, f'name="sort" value="-{key}"')
                descending = self.client.post(self.listing, {"sort": f"-{key}"})
                self.assertEqual(list(descending.context["page"]), rows[::-1])
                self.assertContains(descending, 'aria-sort="descending"', count=1)
        fallback = self.client.post(self.listing, {"sort": "provider__tax_id"})
        self.assertEqual(fallback.context["filters"].order, "-created")
        self.assertEqual(list(fallback.context["page"]), [other, self.case])

    def test_combined_filters_match_displayed_fields_and_include_date_endpoints(self):
        Case.objects.filter(pk=self.case.pk).update(created_at=datetime(2026, 3, 7, 23, 59, 59, tzinfo=timezone.utc))
        data = {
            "q": "000A", "patient": "sample JAMIE", "provider": "harb", "insurer": "eac",
            "loss_from": "2026-02-01", "loss_to": "2026-02-01",
            "created_from": "2026-03-07", "created_to": "2026-03-07",
            "balance_min": "4171.86", "balance_max": "4171.86",
        }
        result = self.client.post(self.listing, data)
        self.assertEqual(list(result.context["page"]), [self.case])
        self.assertContains(result, 'name="clear" value="patient" formnovalidate')
        self.assertContains(result, "Date of loss</strong> · Feb 1, 2026")
        self.assertContains(result, "Remaining balance</strong> · $4,171.86")
        self.assertNotContains(result, "?patient=")
        for field, miss in (("patient", "Harbor"), ("provider", "Beacon"), ("insurer", "Alternate"),
                            ("loss_from", "2026-02-02"), ("loss_to", "2026-01-31"),
                            ("created_from", "2026-03-08"), ("created_to", "2026-03-06"),
                            ("balance_min", "4171.87"), ("balance_max", "4171.85")):
            with self.subTest(field=field):
                key = field.split("_")[0]
                params = {k: v for k, v in data.items() if not k.startswith(key)}
                params[field] = miss
                result = self.client.post(self.listing, params)
                self.assertContains(result, "No matching cases")
                self.assertContains(result, 'name="sort"', count=10)
                cleared = self.client.post(self.listing, {**params, "clear": key})
                self.assertEqual(list(cleared.context["page"]), [self.case])
                self.assertEqual(len([col for col in cleared.context["columns"] if col["summary"]]), 5)

    def test_directory_filters_include_unused_records_in_alphabetical_order(self):
        office = MedicalServiceProvider.objects.create(name="Zoo", short_name="alpine", address="West", tax_id="098765432")
        insurer = InsuranceCompany.objects.create(short_name="atlas", address="East", contact_name="Sam")
        insurer.names.create(name="Atlas Ltd")
        result = self.client.post(self.listing, {"provider_id": office.pk})
        self.assertContains(result, "No matching cases")
        self.assertContains(result, 'type="checkbox" name="provider_id"', count=2)
        self.assertContains(result, '<select name="insurer_id"')
        self.assertContains(result, '<span>alpine</span>', html=True)
        fields = result.context["filters"].fields
        self.assertEqual(fields["provider_id"].choices, [
            (str(office.pk), "alpine"), (str(self.provider.pk), self.provider.short_name),
        ])
        self.assertEqual(fields["insurer_id"].choices[1:], [
            (str(insurer.pk), "atlas"), (str(self.insurer.pk), self.insurer.short_name),
        ])
        self.assertNotContains(result, office.tax_id)
        self.assertNotContains(result, "Atlas Ltd")

    def test_pick_one_directory_record_or_search_across_similar_names(self):
        office = MedicalServiceProvider.objects.create(
            name="East Clinic", short_name=self.provider.short_name, address="30 East Street", tax_id=self.provider.tax_id,
        )
        insurer = InsuranceCompany.objects.create(
            short_name=self.insurer.short_name, address="2 Main Street", contact_name="Sam",
        )
        insurer.names.create(name="Another Beacon")
        other = CaseForm({**self.data, "provider": office.pk, "insurance_company": insurer.pk}).save()
        for key, record, term in (("provider", office, "HbC"), ("insurer", insurer, "EAC")):
            with self.subTest(key=key):
                result = self.client.post(self.listing, {f"{key}_id": record.pk})
                self.assertEqual(list(result.context["page"]), [other])
                self.assertContains(result, f"{record.address} (#{record.pk})")
                self.assertNotContains(result, office.tax_id)
                partial = self.client.post(self.listing, {key: term})
                self.assertCountEqual(partial.context["page"], [self.case, other])
                self.assertContains(partial, f"Contains “{term}”")
        selected = {"provider_id": office.pk, "insurer_id": self.insurer.pk}
        self.assertContains(self.client.post(self.listing, selected), "No matching cases")
        cleared = self.client.post(self.listing, {**selected, "clear": "provider"})
        self.assertEqual(list(cleared.context["page"]), [self.case])

    def test_cases_hide_provider_only_for_one_explicit_office(self):
        east = MedicalServiceProvider.objects.create(
            name="East Clinic", short_name="HBC East", address="East Street", tax_id="012345678",
        )
        third = MedicalServiceProvider.objects.create(
            name="South Clinic", short_name="South", address="South Street", tax_id="012345678",
        )
        other = CaseForm({**self.data, "provider": east.pk, "patient_first_name": "Alice"}).save()
        excluded = CaseForm({**self.data, "provider": third.pk}).save()
        for selection in ([east.pk], [east.pk, east.pk]):
            one = self.client.post(self.listing, {"provider_id": selection})
            self.assertEqual(list(one.context["page"]), [other])
            self.assertContains(one, "<span>HBC East</span>", html=True)
            self.assertNotContains(one, 'data-label="Provider"')
            self.assertNotContains(one, 'name="sort" value="provider"')
            self.assertContains(one, 'name="sort"', count=9)

        data = {"provider_id": [east.pk, self.provider.pk], "sort": "provider", "q": "Sample"}
        multiple = self.client.post(self.listing, data)
        self.assertEqual(list(multiple.context["page"]), [other, self.case])
        self.assertContains(multiple, "<span>2 providers</span>", html=True)
        self.assertContains(multiple, 'data-label="Provider"', count=2)
        other.close(actor=None, reason=None, other_reason="Complete", comment="")
        active = self.client.post(self.listing, data)
        self.assertEqual(list(active.context["page"]), [self.case])
        self.assertContains(active, 'data-label="Provider"', count=1)
        closed = self.client.post(self.listing, {**data, "show_status": "closed"})
        self.assertEqual(list(closed.context["page"]), [other])
        self.assertContains(closed, 'data-label="Provider"', count=1)
        cleared = self.client.post(self.listing, {**data, "clear": "provider", "status": "all"})
        self.assertCountEqual(cleared.context["page"], [self.case, other, excluded])
        self.assertContains(cleared, 'data-label="Provider"', count=3)

    def test_unknown_or_conflicting_directory_filters_can_be_cleared(self):
        for key, record in (("provider", self.provider), ("insurer", self.insurer)):
            for data in ({f"{key}_id": "unknown"}, {f"{key}_id": record.pk, key: "text"}):
                with self.subTest(data=data):
                    result = self.client.post(self.listing, data)
                    self.assertContains(result, "Check your filters")
                    self.assertNotContains(result, f'href="{self.detail}"')
                    cleared = self.client.post(self.listing, {**data, "clear": key})
                    self.assertEqual(list(cleared.context["page"]), [self.case])

    def test_balance_sort_and_filter_match_the_displayed_cents(self):
        for paid in ("9999.99", "10000.01", "9990.00", "9900.00"):
            CaseForm({**self.data, "amount_paid": paid}).save()
        result = self.client.post(self.listing, {"sort": "balance"})
        self.assertEqual([case.balance for case in result.context["page"]], [
            Decimal("0"), Decimal("0.01"), Decimal("10"), Decimal("100"), Decimal("4171.86"),
        ])
        for value in ("0", "0.01", "10.00", "4171.86"):
            result = self.client.post(self.listing, {"balance_min": value, "balance_max": value})
            self.assertEqual([case.balance for case in result.context["page"]], [Decimal(value)])

    def test_invalid_filters_keep_controls_for_correction(self):
        for data in ({"created_to": "bad"}, {"loss_from": "2026-01-02", "loss_to": "2026-01-01"},
                     {"balance_min": "-1"}, {"balance_max": "0.001"}, {"balance_min": "3", "balance_max": "1"}):
            with self.subTest(data=data):
                result = self.client.post(self.listing, data)
                self.assertContains(result, "Check your filters")
                self.assertContains(result, 'aria-invalid="true"')
                self.assertNotContains(result, f'href="{self.detail}"')

    def test_filter_order_and_ties_survive_pagination(self):
        for _ in range(100):
            CaseForm({**self.data, "patient_first_name": "Avery"}).save()
        CaseForm({**self.data, "patient_last_name": "Excluded"}).save()
        data = {
            "q": "Harbor", "patient": "Sample", "order": "patient", "balance_min": "0",
            "provider_id": self.provider.pk, "insurer_id": self.insurer.pk,
        }
        first = self.client.post(self.listing, data)
        self.assertNotContains(first, f'href="{self.detail}"')
        self.assertContains(first, 'name="page" value="2"')
        self.assertContains(first, 'name="order" value="patient"')
        second = self.client.post(self.listing, {**data, "page": 2})
        self.assertEqual(list(second.context["page"]), [self.case])
        self.assertContains(second, "Page 2 of 2")
        self.assertContains(second, f'name="provider_id" value="{self.provider.pk}" id="id_provider_id_0" checked')
        self.assertNotContains(second, 'data-label="Provider"')
        self.assertContains(second, f'<option value="{self.insurer.pk}" selected>Beacon</option>', html=True)

    def test_local_preview_admin_and_csrf(self):
        self.assertContains(self.client.get("/admin/"), reverse("admin:main_case_changelist"))
        add = reverse("admin:main_case_add")
        self.assertContains(self.client.get(add), "Same as patient")
        self.assertRedirects(self.client.post(add, self.data), reverse("admin:main_case_changelist"))
        self.assertNotContains(self.client.get(self.admin_edit), 'name="psd_generated_date"')
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            self.assertEqual(strict.post(self.edit, self.data).status_code, 403)
            self.assertEqual(strict.post(self.listing, {"q": "Jamie"}).status_code, 403)

    def test_login_required_outside_local_preview(self):
        for debug, host, address in (
            (False, "localhost", "127.0.0.1"), (True, "localhost", "192.0.2.1"),
            (True, "testserver", "127.0.0.1"),
        ):
            with self.settings(DEBUG=debug):
                client = Client(HTTP_HOST=host, REMOTE_ADDR=address)
                for url in (self.listing, self.add, self.detail, self.edit, self.admin_edit):
                    self.assertRedirects(client.get(url), f"/admin/login/?next={url}", fetch_redirect_response=False)
                self.assertEqual(client.post(self.add, self.data).status_code, 302)
        self.assertEqual(Case.objects.count(), 1)

    @override_settings(DEBUG=False)
    def test_staff_case_permissions_in_directory_and_admin(self):
        user = User.objects.create_user("reader")
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.listing).status_code, 403)
        user.is_staff = True
        user.save()
        self.assertNotContains(self.client.get(self.listing), self.add)
        self.assertNotContains(self.client.get(self.detail), self.edit)
        self.assertContains(self.client.get(self.admin_edit), self.case.case_number)
        for url in (self.edit, self.add, self.admin_edit):
            self.assertEqual(self.client.post(url, self.data).status_code, 403)
        user.user_permissions.set([Permission.objects.get(codename="add_case")])
        add_only = self.client.get(self.add)
        self.assertEqual(add_only.context["form"].initial, {})
        self.assertNotContains(add_only, "Save and add another")
        self.assertRedirects(self.client.post(self.add, self.data), self.add)
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        user.user_permissions.set([Permission.objects.get(codename="change_case")])
        self.assertRedirects(self.client.post(self.edit, self.data), self.detail)
