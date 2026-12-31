from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import Lawyer


class LawyerDirectoryTests(TestCase):
    data = {
        "firm": "Harbor Law",
        "name": "Jordan Lee",
        "phone": "(555) 010-0142",
        "email": "jlee@example.org",
    }

    def setUp(self):
        self.listing = reverse("lawyer_list")
        self.add = reverse("lawyer_add")

    def test_dashboard_and_empty_directory(self):
        self.assertEqual(self.listing, "/lawyers")
        self.assertContains(self.client.get("/"), f'href="{self.listing}"')
        directory = self.client.get(self.listing)
        self.assertContains(directory, "<h1>Lawyers</h1>")
        self.assertContains(directory, "No lawyers yet")
        self.assertContains(directory, self.add)
        self.assertRedirects(self.client.get("/lawyers/?q=Lee&page=2"), "/lawyers?q=Lee&page=2")
        self.assertEqual(self.client.post(self.listing).status_code, 405)

    def test_add_requires_only_firm_and_name(self):
        form = self.client.get(self.add).context["form"]
        self.assertEqual(list(form.fields), ["firm", "name", "phone", "email"])
        for field in ("firm", "name"):
            with self.subTest(field=field):
                response = self.client.post(self.add, {**self.data, field: "  "})
                self.assertFormError(response.context["form"], field, "This field is required.")
        self.assertFalse(Lawyer.objects.exists())
        response = self.client.post(self.add, {"firm": " Harbor Law ", "name": " Jordan Lee "})
        self.assertRedirects(response, self.listing)
        lawyer = Lawyer.objects.get()
        self.assertEqual((lawyer.firm, lawyer.name), ("Harbor Law", "Jordan Lee"))
        self.assertEqual((lawyer.phone, lawyer.email), ("", ""))
        self.assertNotContains(self.client.get(self.listing), "mailto:")

    def test_invalid_email_prevents_edit_and_optional_details_can_be_cleared(self):
        lawyer = Lawyer.objects.create(**self.data)
        edit = reverse("lawyer_edit", args=[lawyer.pk])
        self.assertContains(self.client.get(edit), self.data["phone"])
        changes = {"firm": "Bay Law", "name": "J. Lee", "phone": "", "email": ""}
        invalid = self.client.post(edit, {**changes, "email": "invalid"})
        self.assertContains(invalid, "Enter a valid email address.")
        lawyer.refresh_from_db()
        self.assertEqual(lawyer.firm, self.data["firm"])
        self.assertRedirects(self.client.post(edit, changes), self.listing)
        self.assertEqual(Lawyer.objects.values(*changes).get(pk=lawyer.pk), changes)

    def test_search_all_fields_and_contact_links(self):
        self.client.post(self.add, self.data)
        lawyer = Lawyer.objects.get()
        Lawyer.objects.create(firm="Summit Law", name="Sam Gray")
        for query in (" lee ", "HARBOR", "0142", "jlee@"):
            with self.subTest(query=query):
                response = self.client.get(self.listing, {"q": query})
                self.assertContains(response, reverse("lawyer_edit", args=[lawyer.pk]))
                self.assertContains(response, lawyer.firm)
                self.assertContains(response, f'href="tel:{lawyer.phone}"')
                self.assertContains(response, f'href="mailto:{lawyer.email}"')
                self.assertNotContains(response, "Summit Law")
        self.assertContains(self.client.get(self.listing, {"q": "missing"}), "No matching lawyers")

    def test_pagination_keeps_search_and_orders_by_name_within_a_firm(self):
        Lawyer.objects.bulk_create([
            Lawyer(name=f"Lawyer {i:02d}", firm="Bay Law") for i in reversed(range(26))
        ])
        first = self.client.get(self.listing, {"q": "Bay Law"})
        self.assertContains(first, 'href="?q=Bay+Law&amp;page=2"')
        self.assertContains(first, "Lawyer 00")
        self.assertNotContains(first, "Lawyer 25")
        second = self.client.get(self.listing, {"q": "Bay Law", "page": 2})
        self.assertContains(second, "Lawyer 25")

    def test_delete_confirms_the_correct_firm_and_requires_post_with_csrf(self):
        lawyer = Lawyer.objects.create(**self.data)
        other = Lawyer.objects.create(firm="Another Firm", name=lawyer.name)
        delete = reverse("lawyer_delete", args=[lawyer.pk])
        edit = reverse("lawyer_edit", args=[lawyer.pk])
        self.assertContains(self.client.get(edit), delete)
        confirmation = self.client.get(delete)
        self.assertContains(confirmation, lawyer.name)
        self.assertContains(confirmation, lawyer.firm)
        self.assertContains(confirmation, lawyer.email)
        self.assertNotContains(confirmation, other.firm)
        self.assertContains(confirmation, edit)
        self.assertContains(confirmation, "csrfmiddlewaretoken")
        self.assertEqual(Client(enforce_csrf_checks=True).post(delete).status_code, 403)
        self.assertEqual(Lawyer.objects.count(), 2)
        self.assertRedirects(self.client.post(delete), self.listing)
        self.assertEqual(Lawyer.objects.get(), other)
        self.assertEqual(self.client.get(edit).status_code, 404)
        self.assertEqual(self.client.post(delete).status_code, 404)


class LawyerAdminTests(TestCase):
    @override_settings(DEBUG=True)
    def test_local_admin_can_manage_and_search_lawyers(self):
        client = Client(HTTP_HOST="localhost")
        listing = reverse("admin:main_lawyer_changelist")
        self.assertContains(client.get(reverse("admin:index")), listing)
        data = {"firm": "Harbor Law", "name": "Alex Ray"}
        self.assertRedirects(client.post(reverse("admin:main_lawyer_add"), data), listing)
        lawyer = Lawyer.objects.get()
        results = client.get(listing, {"q": "harbor"})
        self.assertContains(results, lawyer.name)
        self.assertContains(results, reverse("lawyer_list"))
        edit = reverse("admin:main_lawyer_change", args=[lawyer.pk])
        self.assertRedirects(client.post(edit, {**data, "phone": "555-0181"}), listing)
        self.assertContains(client.get(reverse("lawyer_list")), "555-0181")
        delete = reverse("admin:main_lawyer_delete", args=[lawyer.pk])
        self.assertRedirects(client.post(delete, {"post": "yes"}), listing)
        self.assertFalse(Lawyer.objects.exists())

    def test_admin_requires_login_and_respects_view_only_permissions(self):
        lawyer = Lawyer.objects.create(firm="Harbor Law", name="Alex Ray")
        listing = reverse("admin:main_lawyer_changelist")
        self.assertRedirects(self.client.get(listing), f"{reverse('admin:login')}?next={listing}")
        viewer = get_user_model().objects.create_user("viewer", is_staff=True)
        viewer.user_permissions.add(Permission.objects.get(codename="view_lawyer"))
        self.client.force_login(viewer)
        self.assertContains(self.client.get(listing), lawyer.name)
        self.assertEqual(self.client.get(reverse("admin:main_lawyer_add")).status_code, 403)
        for action in ("change", "delete"):
            url = reverse(f"admin:main_lawyer_{action}", args=[lawyer.pk])
            self.assertEqual(self.client.post(url).status_code, 403)
