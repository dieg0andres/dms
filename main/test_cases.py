from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Permission, User
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import CaseForm
from .models import Case, InsuranceCompany, MedicalServiceProvider


@override_settings(DEBUG=True)
class CaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.provider = MedicalServiceProvider.objects.create(
            name="Harbor Clinic", address="10 Bay Road", tax_id="012345678",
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
        data = {**self.data, "claim_number": "TEST-456", "comments": notes}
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
            **self.data, "claim_number": "000B-456", "case_number": "FORGED", "balance": "123.45",
            "psd_generated_date": "2026-03-01", "tracking_number": "0012 3456",
            "psd_sent_date": "2026-03-03",
        })
        self.assertEqual(self.provider.cases.count(), 2)
        new = self.insurer.cases.get(claim_number="000B-456")
        self.assertRedirects(response, reverse("case_detail", args=[new.pk]))
        self.assertNotEqual(new.case_number, self.case.case_number)
        self.assertEqual(new.case_number, f"DMS-{new.pk:06d}")
        self.assertEqual(new.balance, Decimal("4171.86"))
        self.assertEqual(new.tracking_number, "0012 3456")
        self.assertEqual(new.psd_sent_date, date(2026, 3, 3))
        self.assertIsNone(new.psd_generated_date)

    def test_names_dates_and_links_follow_the_directory(self):
        detail = self.client.get(self.detail)
        self.assertContains(detail, f'href="{reverse("provider_edit", args=[self.provider.pk])}">Harbor Clinic</a>')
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
            for private in (self.provider.address, self.provider.tax_id, self.insurer.address,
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
            name=self.provider.name, address="30 East Street", tax_id=self.provider.tax_id,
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

    def test_case_search_and_pagination_use_short_name(self):
        for term in ("Jamie Sample", "Sample", "000A", self.case.case_number, "Harbor", "Beacon"):
            result = self.client.post(self.listing, {"q": term})
            self.assertContains(result, self.case.case_number)
            self.assertIn("no-store", result["Cache-Control"])
        self.assertNotContains(self.client.post(self.listing, {"q": "Alternate"}), self.case.case_number)
        for _ in range(25):
            CaseForm(self.data).save()
        second = self.client.post(self.listing, {"q": "Jamie", "page": 2})
        self.assertEqual(len(second.context["page"]), 1)
        self.assertContains(second, self.case.case_number)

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
        self.assertRedirects(self.client.post(self.add, self.data), self.add)
        self.assertEqual(self.client.get(self.detail).status_code, 403)
        user.user_permissions.set([Permission.objects.get(codename="change_case")])
        self.assertRedirects(self.client.post(self.edit, self.data), self.detail)
