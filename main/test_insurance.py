import re

from django.test import Client, TestCase
from django.urls import reverse

from .models import InsuranceCompany, InsuranceCompanyName


class InsuranceCompanyTests(TestCase):
    names = ("Progressive", "Progressive American", "Progressive Express", "Progressive General")

    @classmethod
    def setUpTestData(cls):
        cls.listing = reverse("insurance_company_list")
        cls.add = reverse("insurance_company_add")
        cls.company = InsuranceCompany.objects.create(
            address="41 Bay Street", contact_name="Alex Rivera", phone="555-0174",
        )
        cls.rows = [
            cls.company.names.create(name=name, is_primary=i == 0)
            for i, name in enumerate(cls.names)
        ]
        cls.edit = reverse("insurance_company_edit", args=[cls.company.pk])

    def form_data(self, names, existing=(), primary=0):
        return {
            "address": "17 Main Road",
            "contact_name": "Sam Lee",
            "primary": f"names-{primary}-is_primary",
            "names-TOTAL_FORMS": len(names),
            "names-INITIAL_FORMS": len(existing),
            **{f"names-{i}-name": name for i, name in enumerate(names)},
            **{f"names-{i}-id": row.pk for i, row in enumerate(existing)},
        }

    def assert_primary_selected(self, response, index):
        inputs = re.findall(r'<input\b[^>]*>', response.content.decode())
        checked = [tag for tag in inputs if 'name="primary"' in tag and "checked" in tag]
        self.assertEqual(len(checked), 1)
        self.assertIn('type="radio"', checked[0])
        self.assertIn(f'value="names-{index}-is_primary"', checked[0])

    def test_trailing_slash_redirect_keeps_search_and_pagination(self):
        self.assertEqual(self.listing, "/insurance-companies")
        response = self.client.get(self.listing + "/?q=Express&page=2")
        self.assertRedirects(response, self.listing + "?q=Express&page=2")
        self.assertEqual(self.client.post(self.listing + "/").status_code, 405)

    def test_add_defaults_to_first_name_and_accepts_another_without_phone(self):
        self.assert_primary_selected(self.client.get(self.add), 0)
        names = ["Harbor", "Harbor Mutual"]
        data = self.form_data(names, primary=1)
        self.assertRedirects(self.client.post(self.add, data), self.listing)
        company = InsuranceCompany.objects.get(address="17 Main Road")
        self.assertEqual(company.contact_name, data["contact_name"])
        self.assertEqual(company.phone, "")
        self.assertEqual(company.names.get(is_primary=True).name, names[1])
        self.assertEqual(list(company.names.order_by("pk").values_list("name", flat=True)), names)

    def test_search_any_name_address_contact_or_phone_shows_only_primary_name(self):
        other = InsuranceCompany.objects.create(address="17 Main Road", contact_name="Sam Lee")
        other.names.create(name="Harbor Mutual", is_primary=True)
        for term in ("progressive", "EXPRESS", "bay", "rivera", "0174"):
            with self.subTest(term=term):
                response = self.client.get(self.listing, {"q": term})
                self.assertContains(response, self.company.address, count=1)
                self.assertContains(response, self.company.contact_name)
                self.assertContains(response, self.company.phone)
                self.assertNotContains(response, other.address)
                self.assertContains(response, self.names[0])
                for name in self.names[1:]:
                    self.assertNotContains(response, name)

    def test_pagination_counts_companies_and_orders_by_primary_even_for_alias_matches(self):
        for index in range(25):
            company = InsuranceCompany.objects.create(address="17 Main Road", contact_name="Sam Lee")
            company.names.create(name=f"Progressive {index:02d}")
            company.names.create(name=f"North {index:02d}", is_primary=True)
        first = self.client.get(self.listing, {"q": "Progressive"})
        self.assertContains(first, "26 companies")
        self.assertContains(first, 'href="?q=Progressive&amp;page=2"')
        self.assertContains(first, "North 24")
        self.assertNotContains(first, self.company.address)
        second = self.client.get(self.listing, {"q": "Progressive", "page": 2})
        self.assertContains(second, self.company.address)

    def test_switch_primary_in_either_direction_and_save_phone(self):
        for index, phone in ((2, "555-0182"), (0, "")):
            data = self.form_data(self.names, self.rows, primary=index)
            data["phone"] = phone
            self.assertRedirects(self.client.post(self.edit, data), self.listing)
            self.company.refresh_from_db()
            self.assertEqual(self.company.phone, phone)
            self.assertEqual(self.company.names.get(is_primary=True), self.rows[index])
            self.assertEqual(str(self.company), self.names[index])
            self.assertContains(self.client.get(self.listing), self.names[index])
            self.assert_primary_selected(self.client.get(self.edit), index)

    def test_edit_keeps_the_identity_of_each_surviving_name(self):
        data = self.form_data([*self.names, "Progressive West"], self.rows, primary=4)
        data["names-0-DELETE"] = "on"
        data["names-2-name"] = "Progressive Express Inc."
        self.assertRedirects(self.client.post(self.edit, data), self.listing)
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, data["address"])
        self.assertEqual(self.company.names.get(pk=self.rows[2].pk).name, data["names-2-name"])
        self.assertFalse(self.company.names.filter(pk=self.rows[0].pk).exists())
        self.assertEqual(self.company.names.get(is_primary=True).name, "Progressive West")
        self.assertEqual(list(self.company.names.order_by("pk").values_list("name", flat=True)), [
            self.names[1], data["names-2-name"], self.names[3], "Progressive West",
        ])

    def test_invalid_primary_selection_keeps_previous_company_and_names(self):
        data = self.form_data(self.names, self.rows)
        for changes in (
            {"primary": []},
            {"primary": ["names-1-is_primary", "names-2-is_primary"]},
            {"primary": "names-12-is_primary"},
            {"names-0-DELETE": "on"},
        ):
            with self.subTest(changes=changes):
                self.assertEqual(self.client.post(self.edit, {**data, **changes}).status_code, 200)
                self.company.refresh_from_db()
                self.assertEqual(self.company.address, "41 Bay Street")
                self.assertEqual(self.company.names.get(is_primary=True), self.rows[0])
                self.assertEqual(self.company.names.count(), 4)

    def test_missing_or_duplicate_names_do_not_create_partial_records(self):
        for names in ([], ["   "], ["Harbor", "Harbor"], ["Harbor", "  HARBOR "]):
            with self.subTest(names=names):
                response = self.client.post(self.add, self.form_data(names))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(InsuranceCompany.objects.count(), 1)
                self.assertEqual(InsuranceCompanyName.objects.count(), 4)

    def test_required_fields_and_invalid_post_keeps_name_selection(self):
        data = self.form_data(["Harbor", "Harbor General"], primary=1)
        for field in ("address", "contact_name"):
            with self.subTest(field=field):
                response = self.client.post(self.add, {**data, field: " "})
                self.assertContains(response, "This field is required.")
                self.assertContains(response, 'value="Harbor General"')
                self.assert_primary_selected(response, 1)
                self.assertEqual(InsuranceCompany.objects.count(), 1)

    def test_removing_every_name_does_not_change_the_company(self):
        data = self.form_data(self.names, self.rows)
        for i in range(len(self.rows)):
            data[f"names-{i}-DELETE"] = "on"
        response = self.client.post(self.edit, data)
        self.assertContains(response, "at least one company name")
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, "41 Bay Street")
        self.assertEqual(list(self.company.names.all()), self.rows)

    def test_name_from_another_company_cannot_replace_an_existing_row(self):
        other = InsuranceCompany.objects.create(address="19 Lake Road", contact_name="Sam Lee")
        foreign_name = other.names.create(name="Harbor Mutual", is_primary=True)
        data = self.form_data(self.names, self.rows)
        data["names-0-id"] = foreign_name.pk
        self.assertEqual(self.client.post(self.edit, data).status_code, 200)
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, "41 Bay Street")
        self.assertEqual(other.names.get().name, "Harbor Mutual")

    def test_delete_requires_confirmation_and_removes_all_names(self):
        url = reverse("insurance_company_delete", args=[self.company.pk])
        self.assertContains(self.client.get(url), "csrfmiddlewaretoken")
        self.assertEqual(Client(enforce_csrf_checks=True).post(url).status_code, 403)
        self.assertTrue(InsuranceCompany.objects.exists())
        self.assertRedirects(self.client.post(url), self.listing)
        self.assertFalse(InsuranceCompany.objects.exists())
        self.assertFalse(InsuranceCompanyName.objects.exists())
