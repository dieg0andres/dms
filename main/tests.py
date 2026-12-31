from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import MedicalServiceProvider


class ProviderRouteTests(TestCase):
    def test_root_links_to_cases_and_directories(self):
        # One active count for each open directory. Case and mail counts stay private.
        with self.assertNumQueries(3):
            response = self.client.get("/")
        self.assertTemplateUsed(response, "main/dashboard.html")
        self.assertContains(response, "<h1>Dashboard</h1>")
        self.assertContains(response, f'href="{reverse("case_list")}"')
        self.assertNotContains(response, 'class="case-count"')
        self.assertNotContains(response, 'class="label-count"')
        self.assertContains(response, '<span class="directory-count">0</span>', count=3, html=True)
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

    def test_list_accepts_read_only_filter_posts(self):
        url = reverse("provider_list")
        self.assertEqual(self.client.head(url).status_code, 200)
        self.assertEqual(self.client.post(url, {"sort": "created"}).status_code, 200)
        self.assertEqual(self.client.put(url).status_code, 405)
        self.assertFalse(MedicalServiceProvider.objects.exists())


class DirectoryTests(TestCase):
    data = {
        "name": "Harbor Clinic",
        "short_name": "HC West",
        "address": "41 Bay Street\nSuite 8",
        "tax_id": "012345678",
    }
    empty_contacts = {"contacts-INITIAL_FORMS": 0, "contacts-TOTAL_FORMS": 0}

    @classmethod
    def setUpTestData(cls):
        cls.provider = MedicalServiceProvider.objects.create(**cls.data)
        cls.edit = reverse("provider_edit", args=[cls.provider.pk])
        cls.delete = reverse("provider_delete", args=[cls.provider.pk])

    def test_open_directory_masks_saved_tax_id(self):
        response = self.client.get(reverse("provider_list"))
        self.assertContains(response, "<h1>Medical service providers</h1>")
        self.assertContains(response, self.provider.short_name)
        self.assertNotContains(response, self.provider.name)
        self.assertContains(response, self.provider.masked_tax_id)
        self.assertNotContains(response, self.provider.tax_id)
        self.assertContains(response, self.edit)
        edit = self.client.get(self.edit)
        self.assertContains(edit, f'placeholder="{self.provider.masked_tax_id}"')
        self.assertNotContains(edit, self.provider.tax_id)

    def assert_full_tax_id(self, client):
        listing = client.get(reverse("provider_list"))
        self.assertContains(listing, f'<td data-label="Tax ID">{self.provider.tax_id}</td>')
        edit = client.get(self.edit)
        self.assertContains(edit, f'value="{self.provider.tax_id}"')
        self.assertEqual(edit.context["form"]["tax_id"].value(), self.provider.tax_id)
        for response in (listing, edit):
            self.assertNotContains(response, self.provider.masked_tax_id)
            self.assertIn("no-store", response["Cache-Control"])

    @override_settings(DEBUG=True)
    def test_local_preview_shows_full_tax_id_and_prefills_edit(self):
        client = Client(HTTP_HOST="127.0.0.1")
        self.assert_full_tax_id(client)
        data = {**self.data, **self.empty_contacts, "tax_id": "00-7654321"}
        self.assertRedirects(client.post(self.edit, data), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.tax_id, "007654321")
        self.assert_full_tax_id(client)
        self.assertNotContains(client.get(self.delete), self.provider.tax_id)

    @override_settings(DEBUG=True)
    def test_remote_request_with_local_host_header_keeps_tax_id_masked(self):
        client = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="192.0.2.1")
        for url in (reverse("provider_list"), self.edit):
            self.assertNotContains(client.get(url), self.provider.tax_id)

    def test_staff_need_provider_change_permission_to_see_full_tax_id(self):
        user = get_user_model().objects.create_user("editor", is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename="view_medicalserviceprovider"))
        self.client.force_login(user)
        for url in (reverse("provider_list"), self.edit):
            self.assertNotContains(self.client.get(url), self.provider.tax_id)
        user.user_permissions.add(Permission.objects.get(codename="change_medicalserviceprovider"))
        self.assert_full_tax_id(self.client)

    def test_search_matches_contact_details_but_not_tax_id(self):
        self.provider.contacts.create(name="Test Person", phone="555-0192", email="office@example.org", position="Owner")
        for term in ("harbor", "hc west", "Bay", "0192", "office@", "person", "owner"):
            with self.subTest(term=term):
                response = self.client.get(reverse("provider_list"), {"q": term})
                self.assertEqual(list(response.context["page"]), [self.provider])
        response = self.client.get(reverse("provider_list"), {"q": self.provider.tax_id})
        self.assertContains(response, "No matching providers")

    def test_add_provider_requires_tax_id_but_contact_details_are_optional(self):
        url = reverse("provider_add")
        self.assertContains(self.client.get(url), "csrfmiddlewaretoken")
        data = {"name": "Hill Clinic", "short_name": "Hill", "address": "11 Park Road"}
        self.assertEqual(self.client.post(url, data).status_code, 200)
        self.assertFalse(MedicalServiceProvider.objects.filter(**data).exists())
        response = self.client.post(url, {**data, "tax_id": "09-8765432", **self.empty_contacts})
        self.assertRedirects(response, reverse("provider_list"))
        created = MedicalServiceProvider.objects.get(**data, tax_id="098765432")
        self.assertFalse(created.contacts.exists())

    def test_short_name_required_and_independent_of_official_name(self):
        add = reverse("provider_add")
        page = self.client.get(add)
        self.assertContains(page, "Official name")
        self.assertContains(page, "Copy official name")
        self.assertTrue(page.context["form"].fields["short_name"].required)
        data = {**self.data, **self.empty_contacts, "address": "Other office"}
        for url in (add, self.edit):
            for value in ("", "   ", "X" * 201):
                response = self.client.post(url, {**data, "short_name": value})
                self.assertIn("short_name", response.context["form"].errors)
        self.assertEqual(MedicalServiceProvider.objects.count(), 1)
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.short_name, "HC West")
        self.assertRedirects(self.client.post(add, {**data, "short_name": data["name"]}), reverse("provider_list"))
        office = MedicalServiceProvider.objects.get(address="Other office")
        self.assertEqual(office.short_name, office.name)
        self.assertRedirects(self.client.post(self.edit, {
            **self.data, **self.empty_contacts, "short_name": "  Bay  ",
        }), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual((self.provider.name, self.provider.short_name), ("Harbor Clinic", "Bay"))

    def test_edit_preserves_tax_id_until_replaced(self):
        data = {**self.data, **self.empty_contacts, "name": "Harbor Health", "tax_id": ""}
        self.assertRedirects(self.client.post(self.edit, data), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.name, data["name"])
        self.assertEqual(self.provider.short_name, self.data["short_name"])
        self.assertEqual(self.provider.tax_id, self.data["tax_id"])
        data["tax_id"] = "98-7654321"
        self.assertRedirects(self.client.post(self.edit, data), reverse("provider_list"))
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.tax_id, "987654321")

    def test_invalid_edit_does_not_disclose_saved_id_or_change_record(self):
        response = self.client.post(self.edit, {**self.data, **self.empty_contacts, "name": "", "tax_id": ""})
        self.assertNotContains(response, self.provider.tax_id)
        self.provider.refresh_from_db()
        self.assertEqual(self.provider.name, self.data["name"])
        self.assertEqual(self.provider.tax_id, self.data["tax_id"])

    def test_delete_requires_post_and_csrf_token(self):
        person = self.provider.contacts.create(name="Avery")
        response = self.client.get(self.delete)
        self.assertContains(response, self.provider.name)
        self.assertNotContains(response, self.provider.tax_id)
        self.assertContains(response, "csrfmiddlewaretoken")
        client = Client(enforce_csrf_checks=True)
        self.assertEqual(client.post(self.delete).status_code, 403)
        self.assertTrue(MedicalServiceProvider.objects.filter(pk=self.provider.pk).exists())
        self.assertTrue(self.provider.contacts.filter(pk=person.pk).exists())
        self.assertRedirects(self.client.post(self.delete), reverse("provider_list"))
        self.assertFalse(MedicalServiceProvider.objects.filter(pk=self.provider.pk).exists())
        self.assertFalse(self.provider.contacts.exists())

    def test_search_pagination_keeps_the_query(self):
        MedicalServiceProvider.objects.bulk_create([
            MedicalServiceProvider(
                name=f"North Clinic {i:02d}", short_name=f"North {i:02d}", address="Main Street", tax_id="012345678",
            )
            for i in range(26)
        ])
        first = self.client.get(reverse("provider_list"), {"q": "North Clinic"})
        self.assertContains(first, ">North 00</a>")
        self.assertNotContains(first, ">North 25</a>")
        self.assertContains(first, 'href="?q=North+Clinic&amp;page=2"')
        second = self.client.get(reverse("provider_list"), {"q": "North Clinic", "page": 2})
        self.assertContains(second, ">North 25</a>")
        self.assertNotContains(second, f'href="{self.edit}"')

    def test_duplicate_submission_explains_conflict(self):
        response = self.client.post(reverse("provider_add"), {**self.data, **self.empty_contacts, "tax_id": "01-2345678"})
        self.assertContains(response, "already exists")
        self.assertEqual(MedicalServiceProvider.objects.count(), 1)
