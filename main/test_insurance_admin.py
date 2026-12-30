from django.contrib.admin.models import LogEntry
from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .models import InsuranceCompany, InsuranceCompanyName


class InsuranceAdminTests(TestCase):
    data = {
        "address": "41 Example Street",
        "contact_name": "Alex Rivera",
        "phone": "555-0103",
        "names-INITIAL_FORMS": 0,
        "names-TOTAL_FORMS": 2,
        "names-0-name": "Example Mutual",
        "names-1-name": "Example <Express>",
        "names-1-is_primary": "on",
    }

    def url(self, action, *args, model="insurancecompany"):
        return reverse(f"admin:main_{model}_{action}", args=args)

    def sign_in(self, *permissions):
        user = User.objects.create_user("staff", is_staff=True)
        user.user_permissions.set(
            Permission.objects.filter(content_type__app_label="main", codename__in=permissions)
        )
        self.client.force_login(user)

    @override_settings(DEBUG=True)
    def test_local_admin_finds_any_name_and_displays_the_primary_name_only(self):
        client = Client(HTTP_HOST="localhost")
        listing = self.url("changelist")
        index = client.get("/admin/")
        self.assertContains(index, listing)
        self.assertContains(index, self.url("changelist", model="insurancecompanyname"))
        self.assertRedirects(client.post(self.url("add"), self.data), listing)
        company = InsuranceCompany.objects.get()
        names = client.get(self.url("changelist", model="insurancecompanyname"))
        self.assertContains(names, "Example Mutual")
        self.assertContains(names, "Example &lt;Express&gt;")
        self.assertContains(names, "field-is_primary", count=2)
        for query in ("Example", "Express", "Mutual", "Street", "Rivera", "0103"):
            with self.subTest(query=query):
                page = client.get(listing, {"q": query})
                self.assertEqual(page.context["cl"].result_count, 1)
                self.assertContains(page, f'href="{reverse("insurance_company_list")}"')
                self.assertNotContains(page, "Example Mutual")
                self.assertContains(page, "Example &lt;Express&gt;")
                self.assertContains(page, self.data["phone"])

        first, second = company.names.all()
        change = self.url("change", company.pk)
        data = {
            **self.data, "names-INITIAL_FORMS": 2, "names-0-id": first.pk,
            "names-1-id": second.pk, "names-0-name": "Example General", "names-0-is_primary": "on",
        }
        del data["names-1-is_primary"]
        self.assertRedirects(client.post(change, data), listing)
        self.assertEqual(company.names.get(is_primary=True).pk, first.pk)
        data["names-1-DELETE"] = "on"
        self.assertRedirects(client.post(change, data), listing)
        self.assertEqual(company.names.get().name, "Example General")
        data.update({"names-TOTAL_FORMS": 1, "names-INITIAL_FORMS": 1, "names-0-DELETE": "on"})
        self.assertContains(client.post(change, data), "Enter at least one company name.")
        self.assertEqual(company.names.get().pk, first.pk)
        self.assertRedirects(client.post(self.url("delete", company.pk), {"post": "yes"}), listing)
        self.assertFalse(InsuranceCompanyName.objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    @override_settings(DEBUG=True)
    def test_admin_requires_contact_and_one_primary_but_phone_is_optional(self):
        client = Client(HTTP_HOST="localhost")
        add = self.url("add")
        page = client.get(add)
        self.assertContains(page, "main/admin_company_names.js")
        inline = page.context["inline_admin_formsets"][0].formset
        self.assertTrue(inline.forms[0]["is_primary"].value())
        for fields in ({"contact_name": " "}, {"names-1-is_primary": ""}, {"names-0-is_primary": "on"}):
            with self.subTest(fields=fields):
                self.assertEqual(client.post(add, {**self.data, **fields}).status_code, 200)
                self.assertFalse(InsuranceCompany.objects.exists())
        self.assertRedirects(client.post(add, {**self.data, "phone": ""}), self.url("changelist"))
        self.assertEqual(InsuranceCompany.objects.get().phone, "")

    def test_staff_need_name_permissions_to_create_or_change_names(self):
        self.sign_in(
            "add_insurancecompany", "change_insurancecompany", "delete_insurancecompany",
            "view_insurancecompanyname",
        )
        self.assertEqual(self.client.post(self.url("add"), self.data).status_code, 403)
        self.assertFalse(InsuranceCompany.objects.exists())
        company = InsuranceCompany.objects.create(address="Original", contact_name="Chris")
        name = company.names.create(name="Original name", is_primary=True)
        change = self.url("change", company.pk)
        self.assertContains(self.client.get(change), name.name)
        data = {**self.data, "names-INITIAL_FORMS": 1, "names-TOTAL_FORMS": 1, "names-0-id": name.pk}
        self.assertRedirects(self.client.post(change, data), self.url("changelist"))
        company.refresh_from_db()
        self.assertEqual(company.address, self.data["address"])
        self.assertEqual(company.names.get().name, "Original name")
        self.assertTrue(company.names.get().is_primary)
        self.assertTrue(LogEntry.objects.exists())
        delete = self.url("delete", company.pk)
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertTrue(InsuranceCompanyName.objects.exists())

    def test_staff_without_change_permission_cannot_replace_the_primary_name(self):
        self.sign_in(
            "change_insurancecompany", "view_insurancecompanyname", "add_insurancecompanyname",
        )
        company = InsuranceCompany.objects.create(address="Original", contact_name="Chris")
        first = company.names.create(name="Original name", is_primary=True)
        change = self.url("change", company.pk)
        data = {**self.data, "names-INITIAL_FORMS": 1, "names-0-id": first.pk}
        self.assertContains(self.client.post(change, data), "Select one primary company name.")
        self.assertEqual(company.names.get(is_primary=True).pk, first.pk)
        del data["names-1-is_primary"]
        self.assertRedirects(self.client.post(change, data), self.url("changelist"))
        self.assertEqual(company.names.count(), 2)
        self.assertEqual(company.names.get(is_primary=True).pk, first.pk)

    def test_staff_manage_names_only_through_company(self):
        self.sign_in(*(
            f"{action}_{model}"
            for model in ("insurancecompany", "insurancecompanyname")
            for action in ("view", "add", "change", "delete")
        ))
        listing = self.url("changelist")
        self.assertRedirects(self.client.post(self.url("add"), self.data), listing)
        company = InsuranceCompany.objects.get()
        name = company.names.first()
        for action in ("add", "change", "delete"):
            args = [] if action == "add" else [name.pk]
            url = self.url(action, *args, model="insurancecompanyname")
            self.assertEqual(self.client.post(url, {"post": "yes"}).status_code, 403)
        self.assertEqual(company.names.count(), 2)
        self.assertRedirects(self.client.post(self.url("delete", company.pk), {"post": "yes"}), listing)
        self.assertFalse(InsuranceCompanyName.objects.exists())

    def test_nonlocal_admin_requires_staff_permissions(self):
        listing = self.url("changelist")
        self.assertRedirects(self.client.get(listing), f"{reverse('admin:login')}?next={listing}")
        self.sign_in()
        self.assertEqual(self.client.get(listing).status_code, 403)
        self.assertEqual(self.client.get(self.url("changelist", model="insurancecompanyname")).status_code, 403)
