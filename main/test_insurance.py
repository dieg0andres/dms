from django.test import Client, TestCase
from django.urls import reverse

from .models import InsuranceCompany, InsuranceCompanyName


class InsuranceCompanyTests(TestCase):
    names = ("Progressive Underwriters", "Progressive American", "Progressive Express", "Progressive General")

    @classmethod
    def setUpTestData(cls):
        cls.listing = reverse("insurance_company_list")
        cls.add = reverse("insurance_company_add")
        cls.company = InsuranceCompany.objects.create(
            short_name="PGR", address="41 Bay Street", contact_name="Alex Rivera", phone="555-0174",
        )
        cls.rows = [cls.company.names.create(name=name) for name in cls.names]
        cls.edit = reverse("insurance_company_edit", args=[cls.company.pk])

    def form_data(self, names, existing=()):
        return {
            "address": "17 Main Road",
            "contact_name": "Sam Lee",
            "short_name": "Harbor",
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

    def test_add_independent_short_name_and_multiple_official_names(self):
        page = self.client.get(self.add)
        self.assertContains(page, 'name="short_name"', count=1)
        self.assertContains(page, 'Add another official name')
        self.assertNotContains(page, 'type="radio"')
        names = ["Harbor Marine", "Harbor Mutual"]
        data = self.form_data(names)
        self.assertRedirects(self.client.post(self.add, data), self.listing)
        company = InsuranceCompany.objects.get(address="17 Main Road")
        self.assertEqual(company.contact_name, data["contact_name"])
        self.assertEqual(company.department, "")
        self.assertEqual(company.phone, "")
        self.assertEqual(company.short_name, "Harbor")
        self.assertEqual(list(company.names.values_list("name", flat=True)), names)

    def test_department_can_be_saved_searched_and_cleared(self):
        data = self.form_data(self.names, self.rows)
        department = "Claims & Appeals"
        self.assertRedirects(self.client.post(self.edit, {**data, "department": department}), self.listing)
        form = self.client.get(self.edit).context["form"]
        self.assertFalse(form.fields["department"].required)
        self.assertEqual(form["department"].value(), department)
        result = self.client.get(self.listing, {"q": "appeals"})
        self.assertContains(result, "Claims &amp; Appeals", count=1)
        self.assertRedirects(self.client.post(self.edit, {**data, "department": ""}), self.listing)
        self.company.refresh_from_db()
        self.assertEqual(self.company.department, "")
        self.assertContains(self.client.get(self.listing, {"q": "appeals"}), "No matching companies")

    def test_search_any_name_address_contact_or_phone_shows_only_short_name(self):
        other = InsuranceCompany.objects.create(short_name="HBR", address="17 Main Road", contact_name="Sam Lee")
        other.names.create(name="Harbor Mutual")
        for term in ("pgr", "progressive", "EXPRESS", "bay", "rivera", "0174"):
            with self.subTest(term=term):
                response = self.client.get(self.listing, {"q": term})
                self.assertContains(response, self.company.address, count=1)
                self.assertContains(response, self.company.contact_name)
                self.assertContains(response, self.company.phone)
                self.assertNotContains(response, other.address)
                self.assertContains(response, self.company.short_name)
                for name in self.names:
                    self.assertNotContains(response, name)

    def test_pagination_counts_companies_and_orders_by_short_name_for_official_matches(self):
        for index in range(25):
            company = InsuranceCompany.objects.create(
                short_name=f"North {index:02d}", address="17 Main Road", contact_name="Sam Lee",
            )
            company.names.create(name=f"Progressive {index:02d}")
            company.names.create(name=f"Progressive Mutual {index:02d}")
        first = self.client.get(self.listing, {"q": "Progressive"})
        self.assertContains(first, "26 companies")
        self.assertContains(first, 'href="?q=Progressive&amp;page=2"')
        self.assertContains(first, "North 24")
        self.assertNotContains(first, self.company.address)
        second = self.client.get(self.listing, {"q": "Progressive", "page": 2})
        self.assertContains(second, self.company.address)

    def test_short_name_and_phone_change_independently_of_official_names(self):
        data = self.form_data(self.names, self.rows)
        data.update(short_name="PG", phone="555-0182")
        self.assertRedirects(self.client.post(self.edit, data), self.listing)
        self.company.refresh_from_db()
        self.assertEqual(self.company.phone, data["phone"])
        self.assertEqual(str(self.company), "PG")
        self.assertEqual(list(self.company.names.values_list("name", flat=True)), list(self.names))
        self.assertContains(self.client.get(self.listing), ">PG</a>")
        self.assertNotContains(self.client.get(self.edit), 'name="primary"')

    def test_edit_keeps_the_identity_of_each_surviving_name(self):
        data = self.form_data([*self.names, "Progressive West"], self.rows)
        data["names-0-DELETE"] = "on"
        data["names-2-name"] = "Progressive Express Inc."
        self.assertRedirects(self.client.post(self.edit, data), self.listing)
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, data["address"])
        self.assertEqual(self.company.names.get(pk=self.rows[2].pk).name, data["names-2-name"])
        self.assertFalse(self.company.names.filter(pk=self.rows[0].pk).exists())
        self.assertEqual(list(self.company.names.order_by("pk").values_list("name", flat=True)), [
            self.names[1], data["names-2-name"], self.names[3], "Progressive West",
        ])

    def test_missing_or_duplicate_names_do_not_create_partial_records(self):
        for names in ([], ["   "], ["Harbor", "Harbor"], ["Harbor", "  HARBOR "]):
            with self.subTest(names=names):
                response = self.client.post(self.add, self.form_data(names))
                self.assertEqual(response.status_code, 200)
                self.assertEqual(InsuranceCompany.objects.count(), 1)
                self.assertEqual(InsuranceCompanyName.objects.count(), 4)

    def test_required_fields_and_invalid_post_keeps_official_names(self):
        data = self.form_data(["Harbor", "Harbor General"])
        for field in ("short_name", "address", "contact_name"):
            with self.subTest(field=field):
                response = self.client.post(self.add, {**data, field: " "})
                self.assertContains(response, "This field is required.")
                self.assertContains(response, 'value="Harbor General"')
                self.assertEqual(InsuranceCompany.objects.count(), 1)

    def test_removing_every_name_does_not_change_the_company(self):
        data = self.form_data(self.names, self.rows)
        for i in range(len(self.rows)):
            data[f"names-{i}-DELETE"] = "on"
        response = self.client.post(self.edit, data)
        self.assertContains(response, "at least one official company name")
        self.company.refresh_from_db()
        self.assertEqual(self.company.address, "41 Bay Street")
        self.assertEqual(list(self.company.names.all()), self.rows)

    def test_name_from_another_company_cannot_replace_an_existing_row(self):
        other = InsuranceCompany.objects.create(short_name="HBR", address="19 Lake Road", contact_name="Sam Lee")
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
