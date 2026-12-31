from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .models import MedicalServiceProvider, MedicalServiceProviderContact


class ProviderContactTests(TestCase):
    data = {"name": "Example Clinic", "short_name": "Example", "address": "123 Example Street", "tax_id": "012345678"}

    @classmethod
    def setUpTestData(cls):
        cls.listing = reverse("provider_list")
        cls.add = reverse("provider_add")

    def payload(self, *rows):
        return {
            **self.data,
            "contacts-INITIAL_FORMS": sum("id" in row for row in rows),
            "contacts-TOTAL_FORMS": len(rows),
            **{f"contacts-{i}-{field}": value for i, row in enumerate(rows) for field, value in row.items()},
        }

    def test_create_edit_and_remove_all_contacts_without_changing_the_provider_id(self):
        page = self.client.get(self.add)
        self.assertContains(page, "Add contact")
        self.assertNotContains(page, 'name="contact_name"')
        self.assertEqual(page.context["contacts"].total_form_count(), 0)
        data = self.payload(
            {"name": "Alex Rivera"},
            {"name": "Alex Rivera", "phone": "0123 ext 5", "email": "alex@example.org", "position": "Director"},
        )
        self.assertRedirects(self.client.post(self.add, data), self.listing)
        provider = MedicalServiceProvider.objects.get()
        first, second = provider.contacts.all()
        self.assertEqual((first.name, first.phone, first.email, first.position), ("Alex Rivera", "", "", ""))
        self.assertEqual((second.phone, second.email, second.position), ("0123 ext 5", "alex@example.org", "Director"))
        edit = reverse("provider_edit", args=[provider.pk])
        page = self.client.get(edit)
        self.assertNotContains(page, provider.tax_id)
        self.assertContains(page, 'value="alex@example.org"')
        updated = self.payload(
            {"id": first.pk, "DELETE": "on"}, {"id": second.pk, "name": "A. Rivera"}, {"name": "Jamie"},
        )
        updated.update(tax_id="", name="Updated clinic")
        self.assertRedirects(self.client.post(edit, updated), self.listing)
        provider.refresh_from_db()
        self.assertEqual(provider.tax_id, self.data["tax_id"])
        self.assertEqual(provider.name, "Updated clinic")
        self.assertFalse(provider.contacts.filter(pk=first.pk).exists())
        second.refresh_from_db()
        self.assertEqual((second.name, second.phone, second.email, second.position), ("A. Rivera", "", "", ""))
        self.assertEqual(provider.contacts.last().name, "Jamie")

        removed = self.payload(*({"id": p.pk, "DELETE": "on"} for p in provider.contacts.all()))
        self.assertRedirects(self.client.post(edit, removed), self.listing)
        self.assertFalse(provider.contacts.exists())
        self.assertContains(self.client.get(self.listing), "—")

    def test_invalid_person_blocks_all_changes_and_keeps_entered_values(self):
        provider = MedicalServiceProvider.objects.create(**self.data)
        original = provider.contacts.create(name="Existing")
        edit = reverse("provider_edit", args=[provider.pk])
        for row, field in (({}, "name"), ({"name": "  ", "position": "Owner"}, "name"),
                           ({"name": "Lee", "email": "bad"}, "email")):
            with self.subTest(row=row):
                data = self.payload({"id": original.pk, "DELETE": "on"}, {"name": "Keep this"}, row)
                data.update(tax_id="", address="Changed")
                response = self.client.post(edit, data)
                self.assertEqual(response.status_code, 200)
                self.assertIn(field, response.context["contacts"].forms[2].errors)
                self.assertContains(response, 'value="Keep this"')
                self.assertNotContains(response, self.data["tax_id"])
                provider.refresh_from_db()
                self.assertEqual(provider.address, self.data["address"])
                self.assertEqual(provider.contacts.get(), original)
        with self.assertRaises(IntegrityError), transaction.atomic():
            provider.contacts.create(name="   ")

    def test_offices_with_the_same_name_and_tax_id_own_separate_people(self):
        first = MedicalServiceProvider.objects.create(**self.data)
        other = MedicalServiceProvider.objects.create(**{**self.data, "address": "Another office"})
        ours = first.contacts.create(name="Sam")
        theirs = other.contacts.create(name="Jo")
        url = reverse("provider_edit", args=[first.pk])
        self.assertNotContains(self.client.get(url), 'value="Jo"')
        for rows in (
            [], [{"id": theirs.pk, "name": "Changed"}], [{"id": theirs.pk, "DELETE": "on"}],
            [{"id": ours.pk, "name": "Sam"}, {"name": "Lee", "provider": other.pk}],
        ):
            with self.subTest(rows=rows):
                data = self.payload(*rows)
                data["name"] = "Changed"
                self.assertEqual(self.client.post(url, data).status_code, 200)
                first.refresh_from_db()
                self.assertEqual(first.name, self.data["name"])
                self.assertEqual(first.contacts.get().name, "Sam")
                self.assertEqual(other.contacts.get().name, "Jo")

    def test_more_than_eighteen_contacts_and_updates_on_the_next_page(self):
        data = self.payload(*({"name": f"Person {i}"} for i in range(26)))
        self.assertRedirects(self.client.post(self.add, data), self.listing)
        provider = MedicalServiceProvider.objects.get()
        edit = reverse("provider_edit", args=[provider.pk])
        self.assertContains(self.client.get(edit), '?contacts=2#contacts-group')
        page = self.client.get(edit + "?contacts=2")
        self.assertContains(page, 'value="Person 25"')
        self.assertNotContains(page, 'value="Person 0"')
        change = self.payload({"id": provider.contacts.last().pk, "name": "Updated"}, {"name": "Another"})
        self.assertRedirects(self.client.post(edit + "?contacts=2", change), self.listing)
        self.assertEqual(provider.contacts.count(), 27)
        self.assertEqual(provider.contacts.first().name, "Person 0")
        self.assertEqual(provider.contacts.last().name, "Another")

    @override_settings(DEBUG=True)
    def test_admin_and_directory_show_escaped_searchable_contacts_once_per_provider(self):
        client = Client(HTTP_HOST="localhost")
        data = self.payload(
            {"name": "Alex <Rivera>", "phone": "555-0199", "email": "contact@example.org", "position": "Billing"},
            {"name": "Sam", "position": "Billing"},
        )
        listing = reverse("admin:main_medicalserviceprovider_changelist")
        response = client.post(reverse("admin:main_medicalserviceprovider_add"), data)
        self.assertRedirects(response, listing)
        for url in (listing, self.listing):
            for query in ("rivera", "0199", "contact@", "billing"):
                with self.subTest(url=url, query=query):
                    response = client.get(url, {"q": query})
                    self.assertContains(response, "Alex &lt;Rivera&gt;", count=1)
                    self.assertNotContains(response, "Alex <Rivera>")
                    self.assertContains(response, "555-0199")
                    self.assertContains(response, "contact@example.org")
                    if url == self.listing:
                        self.assertContains(response, self.data["tax_id"])
                    else:
                        self.assertNotContains(response, self.data["tax_id"])
        index = reverse("admin:main_medicalserviceprovidercontact_changelist")
        self.assertContains(client.get("/admin/"), index)
        self.assertEqual(client.get(index, {"q": "billing"}).context["cl"].result_count, 2)
        person = MedicalServiceProviderContact.objects.first()
        url = reverse("admin:main_medicalserviceprovidercontact_change", args=[person.pk])
        self.assertFalse(client.get(url).context["has_change_permission"])


class ProviderContactMigrationTests(TransactionTestCase):
    def test_migration_preserves_people_and_office_details_and_skips_blank_contacts(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0013_insurer_contacts")]
        current = [("main", "0014_provider_contacts")]
        executor.migrate(previous)
        Provider = executor.loader.project_state(previous).apps.get_model("main", "MedicalServiceProvider")
        offices = [
            Provider.objects.create(name="Clinic", address=f"{i} Street", tax_id="012345678", **data)
            for i, data in enumerate((
                {}, {"contact_name": "Sam", "phone": "0123", "email": "sam@example.org"},
                {"phone": "555-0161"}, {"email": "office@example.org"},
            ))
        ]
        executor = MigrationExecutor(connection)
        executor.migrate(current)
        Contact = executor.loader.project_state(current).apps.get_model("main", "MedicalServiceProviderContact")
        self.assertEqual(list(Contact.objects.order_by("provider_id").values_list(
            "provider_id", "name", "phone", "email", "position",
        )), [
            (offices[1].pk, "Sam", "0123", "sam@example.org", ""),
            (offices[2].pk, "Office", "555-0161", "", ""),
            (offices[3].pk, "Office", "", "office@example.org", ""),
        ])
        Contact.objects.create(provider_id=offices[1].pk, name="Another", position="Director")
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(previous)
        self.assertEqual(Contact.objects.count(), 4)
