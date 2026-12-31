from datetime import datetime, timezone

from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import InsuranceCompany, MedicalServiceProvider


@override_settings(DEBUG=True)
class DirectoryFilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.providers = reverse("provider_list")
        cls.insurers = reverse("insurance_company_list")
        cls.offices, cls.companies = [], []
        for index, (name, address, contact, tax_id, count) in enumerate([
            ("West", "Bay Road", "Alex", "004569999", 2),
            ("alpine", "City Way", "Zoe", "700000012", 0),
            ("North", "ash Street", "morgan", "100000056", 1),
        ]):
            office = MedicalServiceProvider.objects.create(
                name=f"Clinic {index}", short_name=name, address=address, tax_id=tax_id,
            )
            company = InsuranceCompany.objects.create(
                short_name=name, address=address, contact_name=contact, phone=f"555-210{index}",
            )
            company.names.create(name=f"Business {index}")
            company.names.create(name=f"Business alias {index}")
            for record in (office, company):
                type(record).objects.filter(pk=record.pk).update(
                    created_at=datetime(2026, 1, 3-index, 23, 59, 59, tzinfo=timezone.utc),
                )
            for people in (office.contacts, company.personal_contacts):
                for i in range(count):
                    people.create(
                        name=f"Jamie {i}", position="Billing", phone=f"555-88{index}{i}",
                        email=f"billing{index}{i}@example.org",
                    )
            cls.offices.append(office)
            cls.companies.append(company)

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")

    def test_five_data_columns_in_each_directory_sort_in_both_directions(self):
        for url, records, name, extra, order in (
            (self.providers, self.offices, "provider", "tax_id", [0, 2, 1]),
            (self.insurers, self.companies, "insurer", "official", [0, 2, 1]),
        ):
            response = self.client.get(url)
            self.assertContains(response, 'name="sort"', count=5)
            self.assertContains(response, 'name="table-filters"', count=5)
            self.assertContains(response, 'class="edit-link"', count=3)
            for key, indices in ((name, [1, 2, 0]), ("address", [2, 0, 1]), ("contacts", [1, 2, 0]),
                                 ("created", [2, 1, 0]), (extra, order)):
                with self.subTest(url=url, key=key):
                    expected = [records[i] for i in indices]
                    up = self.client.post(url, {"sort": key})
                    self.assertEqual(list(up.context["page"]), expected)
                    self.assertContains(up, 'aria-sort="ascending"', count=1)
                    down = self.client.post(url, {"sort": f"-{key}"})
                    self.assertEqual(list(down.context["page"]), expected[::-1])
                    self.assertContains(down, 'aria-sort="descending"', count=1)
            invalid = self.client.post(url, {"sort": "personal_contacts__email"})
            self.assertEqual(invalid.context["filters"].order, name)

    def test_match_exact_record_or_partial_name_and_combine_filter_terms(self):
        for url, records, key in ((self.providers, self.offices, "provider"), (self.insurers, self.companies, "insurer")):
            with self.subTest(url=url):
                combined = {
                    "q": "Jamie", key: "weS", "address": "bay", "contacts": "billing",
                    "created_from": "2026-01-03", "created_to": "2026-01-03",
                }
                result = self.client.post(url, combined)
                self.assertEqual(list(result.context["page"]), [records[0]])
                self.assertContains(result, "2 contacts", count=1)
                self.assertContains(result, "<details open>")
                selected = {key + "_id": records[1].pk, "address": "bay"}
                empty = self.client.post(url, selected)
                self.assertContains(empty, "No matching")
                self.assertContains(empty, 'name="sort"', count=5)
                recovered = self.client.post(url, {**selected, "clear": "address"})
                self.assertEqual(list(recovered.context["page"]), [records[1]])
                invalid = self.client.post(url, {"created_to": "2026-01-01", "created_from": "2026-01-02"})
                self.assertContains(invalid, "Check your filters")

    def test_provider_filter_matches_either_name_and_lists_only_short_names(self):
        for term in ("Clinic 2", "nor"):
            result = self.client.post(self.providers, {"provider": term})
            self.assertEqual(list(result.context["page"]), [self.offices[2]])
            self.assertContains(result, ">North</a>")
            self.assertNotContains(result, ">Clinic 2</a>")

    def test_contact_filters_match_all_fields_without_duplicating_rows_or_changing_counts(self):
        for url, records in ((self.providers, self.offices), (self.insurers, self.companies)):
            with self.subTest(url=url):
                for term in ("Jamie 1", "8801", "BILLING01@", "Billing"):
                    result = self.client.post(url, {"contacts": term, "sort": "-contacts"})
                    expected = [records[0], records[2]] if term == "Billing" else [records[0]]
                    self.assertEqual(list(result.context["page"]), expected)
                    self.assertContains(result, "2 contacts", count=1)
                none = self.client.post(url, {"contact_status": "without"})
                self.assertEqual(list(none.context["page"]), [records[1]])
                some = self.client.post(url, {"contact_status": "with", "sort": "contacts"})
                self.assertEqual(list(some.context["page"]), [records[2], records[0]])
        for term in ("aLeX", "2100"):
            result = self.client.post(self.insurers, {"official": term, "q": "Business", "sort": "contacts"})
            self.assertEqual(list(result.context["page"]), [self.companies[0]])
        self.assertFalse(self.client.post(self.insurers, {"official": "Jamie"}).context["page"])

    def test_tax_id_controls_use_only_the_digits_the_visitor_can_see(self):
        result = self.client.post(self.providers, {"tax_id": "00-4569999"})
        self.assertEqual(list(result.context["page"]), [self.offices[0]])
        self.assertIn("no-store", result["Cache-Control"])
        masked = Client(HTTP_HOST="localhost", REMOTE_ADDR="192.0.2.1")
        result = masked.post(self.providers, {"sort": "tax_id"})
        self.assertEqual(list(result.context["page"]), [
            self.offices[1], self.offices[2], self.offices[0],
        ])
        self.assertNotContains(result, self.offices[0].tax_id)
        self.assertFalse(masked.post(self.providers, {"tax_id": "0045"}).context["page"])
        visible = masked.post(self.providers, {"tax_id": "9999"})
        self.assertEqual(list(visible.context["page"]), [self.offices[0]])
        self.assertContains(masked.post(self.providers, {"tax_id": "12345"}), "Check your filters")

    def test_search_and_column_filters_apply_before_pagination_and_require_csrf(self):
        for index in range(26):
            name = f"Test {index:02d}"
            MedicalServiceProvider.objects.create(name=name, short_name=name, address="Oak Road", tax_id="012345678")
            InsuranceCompany.objects.create(short_name=name, address="Oak Road", contact_name="Test")
        for url, key in ((self.providers, "provider"), (self.insurers, "insurer")):
            data = {"q": "road", "address": "oak", "order": f"-{key}", "page": 2}
            result = self.client.post(url, data)
            self.assertEqual([str(row) for row in result.context["page"]], ["Test 00"])
            self.assertContains(result, "Page 2 of 2")
            self.assertContains(result, 'name="page" value="1"')
            self.assertNotContains(result, "?address=")
            strict = Client(enforce_csrf_checks=True)
            with self.assertLogs("django.security.csrf", level="WARNING"):
                self.assertEqual(strict.post(url, data).status_code, 403)
