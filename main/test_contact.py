from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import MedicalServiceProvider


class ProviderContactTests(TestCase):
    data = {
        "name": "Example Clinic",
        "address": "123 Example Street",
        "tax_id": "012345678",
        "contact_name": "Alex Rivera",
    }

    def test_directory_can_save_search_and_clear_a_name_without_phone_or_email(self):
        listing = reverse("provider_list")
        self.assertRedirects(self.client.post(reverse("provider_add"), self.data), listing)
        provider = MedicalServiceProvider.objects.get()
        response = self.client.get(listing, {"q": "rivera"})
        self.assertContains(response, self.data["contact_name"])
        self.assertNotContains(response, "—")

        edit = reverse("provider_edit", args=[provider.pk])
        form = self.client.get(edit).context["form"]
        self.assertFalse(form.fields["contact_name"].required)
        self.assertEqual(form["contact_name"].value(), self.data["contact_name"])
        self.assertRedirects(self.client.post(edit, {**self.data, "contact_name": ""}), listing)
        provider.refresh_from_db()
        self.assertEqual(provider.contact_name, "")
        self.assertContains(self.client.get(listing), "—")

    @override_settings(DEBUG=True)
    def test_admin_search_and_directory_display_the_same_escaped_contact(self):
        client = Client(HTTP_HOST="localhost")
        data = {
            **self.data,
            "contact_name": "Alex <Rivera>",
            "phone": "555-0199",
            "email": "contact@example.org",
        }
        listing = reverse("admin:main_medicalserviceprovider_changelist")
        response = client.post(reverse("admin:main_medicalserviceprovider_add"), data)
        self.assertRedirects(response, listing)
        for url in (listing, reverse("provider_list")):
            with self.subTest(url=url):
                response = client.get(url, {"q": "rivera"})
                self.assertContains(response, "Alex &lt;Rivera&gt;")
                self.assertNotContains(response, data["contact_name"])
                self.assertContains(response, data["phone"])
                self.assertContains(response, data["email"])
