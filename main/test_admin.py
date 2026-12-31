from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import MedicalServiceProvider


class ProviderTests(TestCase):
    data = {
        "name": "Example Medical",
        "short_name": "EM West",
        "address": "100 Sample Street\nSuite 2",
        "tax_id": "01-2345678",
    }

    def test_normalizes_tax_id_and_preserves_leading_zeros(self):
        provider = MedicalServiceProvider.objects.create(**self.data)
        provider.refresh_from_db()
        self.assertEqual(provider.tax_id, "012345678")
        self.assertEqual(provider.masked_tax_id, "••••• 5678")
        self.assertEqual(str(provider), provider.short_name)
        provider.tax_id = "012-34-5678"
        provider.full_clean()
        self.assertEqual(provider.tax_id, "012345678")

    def test_short_name_cannot_be_blank_in_admin_or_database(self):
        self.sign_in("add", "view", contacts=True)
        data = {**self.data, "contacts-INITIAL_FORMS": 0, "contacts-TOTAL_FORMS": 0}
        for value in ("", "   "):
            response = self.client.post(self.admin_url("add"), {**data, "short_name": value})
            self.assertIn("short_name", response.context["adminform"].form.errors)
            with self.assertRaises(IntegrityError), transaction.atomic():
                MedicalServiceProvider.objects.create(**{**self.data, "short_name": value})

    def test_rejects_invalid_tax_ids(self):
        provider = MedicalServiceProvider(**self.data)
        for value in ("", "12345678", "1234567890", "12-345678X", "1-23456789"):
            with self.subTest(value=value):
                provider.tax_id = value
                with self.assertRaises(ValidationError) as error:
                    provider.full_clean()
                self.assertIn("tax_id", error.exception.message_dict)

    def test_same_tax_id_allowed_at_another_office(self):
        MedicalServiceProvider.objects.create(**self.data)
        second = MedicalServiceProvider(**self.data)
        second.tax_id = "012345678"
        with self.assertRaisesMessage(ValidationError, "already exists"):
            second.full_clean()
        second.address = "200 Other Street"
        second.full_clean()
        second.save()
        self.assertEqual(MedicalServiceProvider.objects.count(), 2)

    def sign_in(self, *actions, contacts=False):
        user = get_user_model().objects.create_user("staff", is_staff=True)
        models = ["medicalserviceprovider"]
        if contacts:
            models.append("medicalserviceprovidercontact")
        user.user_permissions.set(
            Permission.objects.filter(
                content_type__app_label="main",
                codename__in=[f"{action}_{model}" for action in actions for model in models],
            )
        )
        self.client.force_login(user)

    def admin_url(self, action, *args):
        return reverse(f"admin:main_medicalserviceprovider_{action}", args=args)

    def test_staff_with_permissions_can_manage_providers(self):
        self.sign_in("add", "view", "change", "delete", contacts=True)
        listing = self.admin_url("changelist")
        data = {**self.data, "contacts-INITIAL_FORMS": 0, "contacts-TOTAL_FORMS": 0}
        response = self.client.post(self.admin_url("add"), data)
        self.assertRedirects(response, listing)
        provider = MedicalServiceProvider.objects.get()
        self.assertEqual(provider.tax_id, "012345678")
        created_at = provider.created_at

        response = self.client.get(listing, {"q": "Sample"})
        self.assertContains(response, provider.short_name)
        self.assertNotContains(response, provider.name)
        for term in ("Medical", "West"):
            self.assertContains(self.client.get(listing, {"q": term}), provider.short_name)
        self.assertContains(response, provider.masked_tax_id)
        self.assertNotContains(response, provider.tax_id)
        self.assertNotContains(self.client.get(listing, {"q": "Unknown"}), provider.short_name)

        edit = self.admin_url("change", provider.pk)
        response = self.client.get(edit)
        self.assertContains(response, provider.tax_id)
        self.assertContains(response, "Date created")
        self.assertContains(response, "Last updated")
        self.assertNotContains(response, 'name="created_at"')
        response = self.client.post(edit, {
            **data, "contacts-TOTAL_FORMS": 1, "contacts-0-name": "Jo", "contacts-0-email": "office@example.org",
        })
        self.assertRedirects(response, listing)
        provider.refresh_from_db()
        self.assertEqual(provider.contacts.get().email, "office@example.org")
        self.assertEqual(provider.created_at, created_at)
        self.assertGreater(provider.updated_at, created_at)

        response = self.client.post(self.admin_url("delete", provider.pk), {"post": "yes"})
        self.assertRedirects(response, listing)
        self.assertFalse(MedicalServiceProvider.objects.exists())

    def test_view_permission_masks_tax_id_and_forbids_writes(self):
        self.sign_in("view")
        provider = MedicalServiceProvider.objects.create(**self.data)
        edit = self.admin_url("change", provider.pk)
        response = self.client.get(edit)
        self.assertContains(response, provider.masked_tax_id)
        self.assertNotContains(response, provider.tax_id)
        self.assertEqual(self.client.post(edit, self.data).status_code, 403)
        self.assertEqual(self.client.get(self.admin_url("add")).status_code, 403)
        self.assertEqual(self.client.get(self.admin_url("delete", provider.pk)).status_code, 403)
        response = self.client.get(self.admin_url("changelist"), {"tax_id__startswith": "01"})
        self.assertEqual(response.status_code, 400)

    def test_provider_permission_alone_does_not_allow_admin_contact_access(self):
        self.sign_in("view", "change", "delete")
        provider = MedicalServiceProvider.objects.create(**self.data)
        person = provider.contacts.create(name="Restricted", position="Coordinator")
        listing = self.admin_url("changelist")
        self.assertNotContains(self.client.get(listing), person.name)
        self.assertNotContains(self.client.get(listing, {"q": person.position}), provider.short_name)
        index = reverse("admin:main_medicalserviceprovidercontact_changelist")
        self.assertEqual(self.client.get(index).status_code, 403)
        edit = self.admin_url("change", provider.pk)
        self.assertNotContains(self.client.get(edit), person.name)
        data = {
            **self.data, "contacts-TOTAL_FORMS": 1, "contacts-INITIAL_FORMS": 1,
            "contacts-0-id": person.pk, "contacts-0-DELETE": "on",
        }
        self.assertRedirects(self.client.post(edit, data), listing)
        self.assertEqual(self.client.post(self.admin_url("delete", provider.pk), {"post": "yes"}).status_code, 403)
        self.assertEqual(provider.contacts.get(), person)

    def test_staff_without_permissions_cannot_list_providers(self):
        self.sign_in()
        self.assertEqual(self.client.get(self.admin_url("changelist")).status_code, 403)

    @override_settings(DEBUG=True)
    def test_local_provider_admin_needs_no_account(self):
        client = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR="127.0.0.1")
        data = {**self.data, "contacts-INITIAL_FORMS": 0, "contacts-TOTAL_FORMS": 0}
        listing = self.admin_url("changelist")
        self.assertContains(client.get("/admin/"), listing)
        self.assertRedirects(client.post(self.admin_url("add"), data), listing)
        provider = MedicalServiceProvider.objects.get()
        self.assertContains(client.get(listing), provider.short_name)
        self.assertFalse(get_user_model().objects.exists())

        edit = self.admin_url("change", provider.pk)
        self.assertEqual(client.get(edit).status_code, 200)
        self.assertRedirects(client.post(edit, {**data, "name": "New name"}), listing)
        provider.refresh_from_db()
        self.assertEqual(provider.name, "New name")

        delete = self.admin_url("delete", provider.pk)
        self.assertContains(client.get(delete), provider.short_name)
        self.assertRedirects(client.post(delete, {"post": "yes"}), listing)
        self.assertFalse(MedicalServiceProvider.objects.exists())
        self.assertFalse(get_user_model().objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    @override_settings(DEBUG=True)
    def test_admin_pages_share_the_directory_header_and_styles(self):
        client = Client(HTTP_HOST="localhost")
        for url in (
            reverse("admin:index"),
            self.admin_url("changelist"),
            self.admin_url("add"),
            reverse("admin:auth_permission_changelist"),
        ):
            with self.subTest(url=url):
                response = client.get(url)
                self.assertTemplateUsed(response, "main/site_header.html")
                self.assertContains(response, "/static/main/site.css")
                self.assertContains(response, "/static/main/admin.css")
                self.assertContains(response, reverse("provider_list"))
                self.assertContains(response, "Development")

    @override_settings(DEBUG=True)
    def test_local_dashboard_shows_providers_and_permission_settings_together(self):
        client = Client(HTTP_HOST="localhost", REMOTE_ADDR="127.0.0.1")
        index = client.get("/admin/")
        self.assertContains(index, self.admin_url("changelist"))
        for model in ("user", "group", "permission"):
            url = reverse(f"admin:auth_{model}_changelist")
            self.assertContains(index, url)
            self.assertEqual(client.get(url).status_code, 200)

        user = get_user_model().objects.create_user("example")
        group = Group.objects.create(name="Provider team")
        user.groups.add(group)
        permission = Permission.objects.get(codename="view_medicalserviceprovider")
        user.user_permissions.add(permission)
        permissions = client.get(reverse("admin:auth_permission_changelist"))
        self.assertContains(permissions, permission.codename)
        detail = reverse("admin:auth_user_change", args=[user.pk])
        page = client.get(detail)
        self.assertContains(page, group.name)
        self.assertContains(page, permission.name)
        self.assertNotContains(page, user.password)
        with self.assertLogs("django.request", level="WARNING"):
            self.assertEqual(client.post(detail, {"is_superuser": "on"}).status_code, 403)
        user.refresh_from_db()
        self.assertFalse(user.is_superuser)

    def test_admin_requires_login_outside_local_development(self):
        regular_user = get_user_model().objects.create_user("regular")
        login = reverse("admin:login")
        add = self.admin_url("add")
        for debug, address in ((False, "127.0.0.1"), (True, "192.0.2.1")):
            with self.subTest(debug=debug, address=address), self.settings(DEBUG=debug):
                client = Client(HTTP_HOST="127.0.0.1", REMOTE_ADDR=address)
                for url in ("/admin/", self.admin_url("changelist"), add):
                    self.assertRedirects(client.get(url), f"{login}?next={url}")
                self.assertRedirects(client.post(add, self.data), f"{login}?next={add}")
                client.force_login(regular_user)
                self.assertRedirects(client.get("/admin/"), f"{login}?next=/admin/")
                self.assertFalse(MedicalServiceProvider.objects.exists())
