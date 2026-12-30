from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import MedicalServiceProvider


class ProviderRouteTests(TestCase):
    def test_root_links_to_cases_and_directories(self):
        with self.assertNumQueries(0):
            response = self.client.get("/")
        self.assertTemplateUsed(response, "main/dashboard.html")
        self.assertContains(response, "<h1>Dashboard</h1>")
        self.assertContains(response, f'href="{reverse("case_list")}"')
        self.assertContains(response, "Cases")
        self.assertContains(response, reverse("document_templates"))
        self.assertContains(response, reverse("provider_list"))
        self.assertContains(response, f'href="{reverse("insurance_company_list")}"')
        self.assertContains(response, "Insurance companies")
        self.assertContains(response, reverse("admin:index"))
        self.assertContains(response, "Production")
        self.assertContains(response, "/static/main/site.css")
        self.assertNotContains(response, reverse("provider_add"))
        self.assertEqual(self.client.head("/").status_code, 200)
        self.assertEqual(self.client.post("/").status_code, 405)

    def test_trailing_slash_redirect_keeps_search_and_pagination(self):
        directory = "/medical-service-providers"
        self.assertEqual(reverse("provider_list"), directory)
        response = self.client.get(directory + "/?q=North+Clinic&page=2")
        self.assertRedirects(response, directory + "?q=North+Clinic&page=2")
        self.assertEqual(self.client.head(directory + "/")["Location"], directory)
        self.assertEqual(self.client.post(directory + "/").status_code, 405)

    def test_production_directory(self):
        response = self.client.get(reverse("provider_list"))
        self.assertTemplateUsed(response, "main/provider_list.html")
        self.assertContains(response, "<h1>Medical service providers</h1>")
        self.assertContains(response, reverse("admin:index"))
        self.assertContains(response, reverse("provider_add"))
        self.assertContains(response, "Production")
        self.assertContains(response, "/static/main/home.css")
        self.assertNotContains(response, "Development")

    @override_settings(DEBUG=True)
    def test_development_directory(self):
        self.assertContains(self.client.get(reverse("provider_list")), "Development")

    def test_read_only(self):
        self.assertEqual(self.client.head(reverse("provider_list")).status_code, 200)
        self.assertEqual(self.client.post(reverse("provider_list")).status_code, 405)


class DirectoryTests(TestCase):
    data = {
        "name": "Harbor Clinic",
        "address": "41 Bay Street\nSuite 8",
        "tax_id": "012345678",
        "phone": "555-0192",
        "email": "office@example.org",
    }

    @classmethod
    def setUpTestData(cls):
        cls.provider = MedicalServiceProvider.objects.create(**cls.data)
        cls.edit = reverse("provider_edit", args=[cls.provider.pk])
        cls.delete = reverse("provider_delete", args=[cls.provider.pk])

    def test_open_directory_masks_saved_tax_id(self):
        response = self.client.get(reverse("provider_list"))
        self.assertContains(response, "<h1>Medical service providers</h1>")
        self.assertContains(response, self.provider.name)
        self.assertContains(response, self.provider.masked_tax_id)
        self.assertNotContains(response, self.provider.tax_id)
        self.assertContains(response, self.edit)
        self.assertNotContains(self.client.get(self.edit), self.provider.tax_id)

    def test_search_matches_contact_details_but_not_tax_id(self):
        for term in ("harbor", "Bay", "0192", "office@"):
            with self.subTest(term=term):
                response = self.client.get(reverse("provider_list"), {"q": term})
                self.assertContains(response, self.provider.name)
        response = self.client.get(reverse("provider_list"), {"q": self.provider.tax_id})
        self.assertNotContains(response, self.provider.name)

    def test_add_provider_requires_tax_id_but_contact_details_are_optional(self):
        url = reverse("provider_add")
        self.assertContains(self.client.get(url), "csrfmiddlewaretoken")
        data = {"name": "Hill Clinic", "address": "11 Park Road"}
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(MedicalServiceProvider.objects.filter(**data).exists())
        response = self.client.post(url, {**data, "tax_id": "09-8765432"})
        self.assertRedirects(response, reverse("provider_list"))
        self.assertTrue(MedicalServiceProvider.objects.filter(**data, tax_id="098765432").exists())

    def test_edit_preserves_tax_id_until_replaced(self):
        data = {**self.data, "name": "Harbor Health", "tax_id": ""}
        self.assertRedirects(self.client.post(self.edit, data), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.name, data["name"])
        self.assertEqual(self.provider.tax_id, self.data["tax_id"])
        data["tax_id"] = "98-7654321"
        self.assertRedirects(self.client.post(self.edit, data), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.tax_id, "987654321")

    def test_invalid_edit_does_not_disclose_saved_id_or_change_record(self):
        response = self.client.post(self.edit, {**self.data, "name": "", "tax_id": ""})
        self.assertNotContains(response, self.provider.tax_id)
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.name, self.data["name"])
        self.assertEqual(self.provider.tax_id, self.data["tax_id"])

    def test_delete_requires_post_and_csrf_token(self):
        response = self.client.get(self.delete)
        self.assertContains(response, self.provider.name)
        self.assertNotContains(response, self.provider.tax_id)
        self.assertContains(response, "csrfmiddlewaretoken")
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(self.delete).status_code, 403)
        self.assertTrue(MedicalServiceProvider.objects.filter(pk=self.provider.pk).exists())
        self.assertRedirects(self.client.post(self.delete), reverse("provider_list"))
        self.assertFalse(MedicalServiceProvider.objects.filter(pk=self.provider.pk).exists())

    def test_search_pagination_keeps_the_query(self):
        MedicalServiceProvider.objects.bulk_create([
            MedicalServiceProvider(
                name=f"North Clinic {i:02d}", address="Main Street", tax_id="012345678",
            )
            for i in range(26)
        ])
        first = self.client.get(reverse("provider_list"), {"q": "North Clinic"})
        self.assertContains(first, "North Clinic 00")
        self.assertNotContains(first, "North Clinic 25")
        self.assertContains(first, 'href="?q=North+Clinic&amp;page=2"')
        second = self.client.get(reverse("provider_list"), {"q": "North Clinic", "page": 2})
        self.assertContains(second, "North Clinic 25")
        self.assertNotContains(second, self.provider.name)

    def test_duplicate_submission_explains_conflict(self):
        response = self.client.post(reverse("provider_add"), {**self.data, "tax_id": "01-2345678"})
        self.assertContains(response, "already exists")
        self.assertEqual(MedicalServiceProvider.objects.count(), 1)
