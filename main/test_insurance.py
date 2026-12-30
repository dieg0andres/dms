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
            address="41 Bay Street", contact_name="Alex Rivera",
        )
        cls.rows = [cls.company.names.create(name=name) for name in cls.names]
        cls.edit = reverse("insurance_company_edit", args=[cls.company.pk])

    def form_data(self, names, existing=()):
        return {
            "address": "17 Main Road",
            "names-TOTAL_FORMS": len(names),
            "names-INITIAL_FORMS": len(existing),
            **{f"names-{i}-name": name for i, name in enumerate(names)},
            **{f"names-{i}-id": row.pk for i, row in enumerate(existing)},
        }

    def test_trailing_slash_redirect_keeps_search_and_pagination(self):
        self.assertEqual(self.listing, "/insurance-companies")
        response = self.client.get(self.listing + "/?q=Express&page=2")
        self.assertRedirects(response, self.listing + "?q=Express&page=2")
        self.assertEqual(self.client.post(self.listing + "/").status_code, 405)

    def test_add_multiple_names_with_one_address_and_optional_contact(self):
        self.assertContains(self.client.get(self.add), "names-TOTAL_FORMS")
        names = ["Harbor", "Harbor Mutual"]
        self.assertRedirects(self.client.post(self.add, self.form_data(names)), self.listing)
        company = InsuranceCompany.objects.get(address="17 Main Road")
        self.assertEqual(company.contact_name, "")
        self.assertEqual(list(company.names.values_list("name", flat=True)), names)

    def test_search_any_name_address_or_contact_returns_one_complete_company(self):
        other = InsuranceCompany.objects.create(address="17 Main Road")
        other.names.create(name="Harbor Mutual")
        for term in ("progressive", "EXPRESS", "bay", "rivera"):
            with self.subTest(term=term):
                response = self.client.get(self.listing, {"q": term})
                self.assertContains(response, self.company.address, count=1)
                self.assertContains(response, self.company.contact_name)
                self.assertNotContains(response, other.address)
                for name in self.names:
                    self.assertContains(response, name)

    def test_pagination_counts_companies_even_when_multiple_names_match(self):
        for index in range(25):
            company = InsuranceCompany.objects.create(address="17 Main Road")
            company.names.create(name=f"North {index:02d}")
            company.names.create(name=f"Progressive {index:02d}")
        first = self.client.get(self.listing, {"q": "Progressive"})
        self.assertContains(first, "26 companies")
        self.assertContains(first, 'href="?q=Progressive&amp;page=2"')
        self.assertNotContains(first, self.names[2])
        second = self.client.get(self.listing, {"q": "Progressive", "page": 2})
        self.assertContains(second, self.names[2])

    def test_edit_keeps_the_identity_of_each_surviving_name(self):
        data = self.form_data([*self.names, "Progressive West"], self.rows)
        data["names-1-DELETE"] = "on"
        data["names-2-name"] = "Progressive Express Inc."
        self.assertRedirects(self.client.post(self.edit, data), self.listing)
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, data["address"])
        self.assertEqual(self.company.names.get(pk=self.rows[2].pk).name, data["names-2-name"])
        self.assertFalse(self.company.names.filter(pk=self.rows[1].pk).exists())
        self.assertEqual(list(self.company.names.values_list("name", flat=True)), [
            self.names[0], data["names-2-name"], self.names[3], "Progressive West",
        ])

    def test_missing_or_duplicate_names_do_not_create_partial_records(self):
        for names in ([], ["   "], ["Harbor", "Harbor"], ["Harbor", "  HARBOR "]):
            with self.subTest(names=names):
                response = self.client.post(self.add, self.form_data(names))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(InsuranceCompany.objects.count(), 1)
                self.assertEqual(InsuranceCompanyName.objects.count(), 4)

    def test_address_required_and_invalid_post_keeps_name_fields(self):
        data = self.form_data(["Harbor", "Harbor General"])
        response = self.client.post(self.add, {**data, "address": " "})
        self.assertContains(response, "This field is required.")
        self.assertContains(response, 'value="Harbor General"')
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
        other = InsuranceCompany.objects.create(address="19 Lake Road")
        foreign_name = other.names.create(name="Harbor Mutual")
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
