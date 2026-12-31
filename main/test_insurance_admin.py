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
        "personal_contacts-INITIAL_FORMS": 0,
        "personal_contacts-TOTAL_FORMS": 0,
        "names-INITIAL_FORMS": 0,
        "names-TOTAL_FORMS": 2,
        "names-0-name": "Example Mutual",
        "names-1-name": "Example <Express>",
        "short_name": "EXM",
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
    def test_local_admin_finds_any_name_and_displays_the_short_name_only(self):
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
        self.assertNotContains(names, "field-is_primary")
        for query in ("EXM", "Example", "Express", "Mutual", "Street", "Rivera", "0103"):
            with self.subTest(query=query):
                page = client.get(listing, {"q": query})
                self.assertEqual(page.context["cl"].result_count, 1)
                self.assertContains(page, f'href="{reverse("insurance_company_list")}"')
                self.assertNotContains(page, "Example Mutual")
                self.assertNotContains(page, "Example &lt;Express&gt;")
                self.assertContains(page, "EXM")
                self.assertContains(page, self.data["contact_name"])
                self.assertContains(page, self.data["phone"])

        first, second = company.names.all()
        change = self.url("change", company.pk)
        data = {
            **self.data, "names-INITIAL_FORMS": 2, "names-0-id": first.pk,
            "names-1-id": second.pk, "names-0-name": "Example General", "short_name": "EX",
        }
        self.assertRedirects(client.post(change, data), listing)
        company.refresh_from_db()
        self.assertEqual(company.short_name, "EX")
        data["names-1-DELETE"] = "on"
        self.assertRedirects(client.post(change, data), listing)
        self.assertEqual(company.names.get().name, "Example General")
        data.update({"names-TOTAL_FORMS": 1, "names-INITIAL_FORMS": 1, "names-0-DELETE": "on"})
        self.assertContains(client.post(change, data), "Enter at least one official company name.")
        self.assertEqual(company.names.get().pk, first.pk)
        self.assertRedirects(client.post(self.url("delete", company.pk), {"post": "yes"}), listing)
        self.assertFalse(InsuranceCompanyName.objects.exists())
        self.assertFalse(LogEntry.objects.exists())

    @override_settings(DEBUG=True)
    def test_admin_requires_contact_and_short_name_but_phone_is_optional(self):
        client = Client(HTTP_HOST="localhost")
        add = self.url("add")
        page = client.get(add)
        self.assertContains(page, 'name="short_name"')
        self.assertNotContains(page, 'name="department"')
        inline = page.context["inline_admin_formsets"][0].formset
        self.assertNotIn("is_primary", inline.forms[0].fields)
        for fields in ({"contact_name": " "}, {"short_name": ""}, {"names-TOTAL_FORMS": 0}):
            with self.subTest(fields=fields):
                self.assertEqual(client.post(add, {**self.data, **fields}).status_code, 200)
                self.assertFalse(InsuranceCompany.objects.exists())
        self.assertRedirects(client.post(add, {**self.data, "phone": ""}), self.url("changelist"))
        self.assertEqual(InsuranceCompany.objects.get().phone, "")

    @override_settings(DEBUG=True)
    def test_local_admin_manages_people_on_company_and_offers_read_only_index(self):
        client = Client(HTTP_HOST="localhost")
        model = "insurancecompanypersonalcontact"
        index = self.url("changelist", model=model)
        self.assertContains(client.get("/admin/"), index)
        data = {
            **self.data, "personal_contacts-TOTAL_FORMS": 2,
            "personal_contacts-0-name": "Dana Jones", "personal_contacts-0-position": "Adjuster",
            "personal_contacts-1-name": "Avery Lee",
        }
        self.assertRedirects(client.post(self.url("add"), data), self.url("changelist"))
        company = InsuranceCompany.objects.get()
        person, second = company.personal_contacts.all()
        self.assertContains(client.get(index, {"q": "adjuster"}), "Dana Jones")
        self.assertNotContains(client.get(index, {"q": "adjuster"}), "Avery Lee")
        self.assertContains(client.get(index), f'href="{reverse("insurance_company_list")}"')
        self.assertFalse(client.get(self.url("change", person.pk, model=model)).context["has_change_permission"])
        change = self.url("change", company.pk)
        self.assertContains(client.get(change), "Official contact name")
        data.update({
            "names-INITIAL_FORMS": 2, "names-0-id": company.names.first().pk, "names-1-id": company.names.last().pk,
            "personal_contacts-INITIAL_FORMS": 2, "personal_contacts-0-id": person.pk,
            "personal_contacts-0-email": "dana@example.org", "personal_contacts-1-id": second.pk,
            "personal_contacts-1-DELETE": "on",
        })
        self.assertRedirects(client.post(change, data), self.url("changelist"))
        self.assertEqual(company.personal_contacts.get().email, "dana@example.org")
        self.assertRedirects(client.post(self.url("delete", company.pk), {"post": "yes"}), self.url("changelist"))
        self.assertEqual(client.get(index).context["cl"].result_count, 0)

    def test_staff_without_personal_contact_permissions_cannot_see_or_change_people(self):
        self.sign_in("change_insurancecompany", "delete_insurancecompany", "view_insurancecompanyname",
                     "delete_insurancecompanyname")
        company = InsuranceCompany.objects.create(short_name="EXM", address="11 Street", contact_name="Alex")
        name = company.names.create(name="Example")
        person = company.personal_contacts.create(name="Hidden person")
        change = self.url("change", company.pk)
        self.assertNotContains(self.client.get(change), person.name)
        index = self.url("changelist", model="insurancecompanypersonalcontact")
        self.assertEqual(self.client.get(index).status_code, 403)
        data = {
            **self.data, "names-TOTAL_FORMS": 1, "names-INITIAL_FORMS": 1, "names-0-id": name.pk,
            "personal_contacts-TOTAL_FORMS": 1, "personal_contacts-INITIAL_FORMS": 1,
            "personal_contacts-0-id": person.pk, "personal_contacts-0-name": "New name",
            "personal_contacts-0-DELETE": "on",
        }
        self.assertRedirects(self.client.post(change, data), self.url("changelist"))
        self.assertEqual(company.personal_contacts.get().name, "Hidden person")
        self.assertEqual(self.client.post(self.url("delete", company.pk), {"post": "yes"}).status_code, 403)

    def test_staff_need_name_permissions_to_create_or_change_names(self):
        self.sign_in(
            "add_insurancecompany", "change_insurancecompany", "delete_insurancecompany",
            "view_insurancecompanyname",
        )
        self.assertEqual(self.client.post(self.url("add"), self.data).status_code, 403)
        self.assertFalse(InsuranceCompany.objects.exists())
        company = InsuranceCompany.objects.create(short_name="OR", address="Original", contact_name="Chris")
        name = company.names.create(name="Original name")
        change = self.url("change", company.pk)
        self.assertContains(self.client.get(change), name.name)
        data = {**self.data, "names-INITIAL_FORMS": 1, "names-TOTAL_FORMS": 1, "names-0-id": name.pk}
        self.assertRedirects(self.client.post(change, data), self.url("changelist"))
        company.refresh_from_db()
        self.assertEqual(company.address, self.data["address"])
        self.assertEqual(company.names.get().name, "Original name")
        self.assertTrue(LogEntry.objects.exists())
        delete = self.url("delete", company.pk)
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertTrue(InsuranceCompanyName.objects.exists())

    def test_staff_with_add_permission_cannot_overwrite_an_official_name(self):
        self.sign_in(
            "change_insurancecompany", "view_insurancecompanyname", "add_insurancecompanyname",
        )
        company = InsuranceCompany.objects.create(short_name="OR", address="Original", contact_name="Chris")
        first = company.names.create(name="Original name")
        change = self.url("change", company.pk)
        data = {**self.data, "names-INITIAL_FORMS": 1, "names-0-id": first.pk}
        self.assertRedirects(self.client.post(change, data), self.url("changelist"))
        self.assertEqual(company.names.count(), 2)
        self.assertEqual(company.names.get(pk=first.pk).name, "Original name")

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
