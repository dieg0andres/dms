from django.contrib.auth.models import Permission, User
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.urls import reverse

from .demands import generate_letter, read_document
from .forms import CaseForm
from .models import Case, InsuranceCompany, Lawyer, MedicalServiceProvider
from .test_demands import DemandFixtures, text


@override_settings(DEBUG=True)
class DirectoryStatusTests(DemandFixtures, TestCase):
    def setUp(self):
        super().setUp()
        self.provider = self.case.provider
        self.lawyer = Lawyer.objects.create(name="Taylor Doe", firm="Example Law")
        self.parties = (("provider", self.provider), ("insurance_company", self.insurer))
        self.edit = reverse("case_edit", args=[self.case.pk])
        self.data = {
            "provider": self.provider.pk, "insurance_company": self.insurer.pk,
            "patient_first_name": "Jamie", "patient_last_name": "Doe", "policyholder_is_patient": "on",
            "claim_number": "Example", "date_of_loss": "2026-01-01", "service_start": "2026-01-02",
            "service_end": "2026-01-03", "provider_charge": "12400.00", "amount_paid": "100.22",
        }

    def deactivate_parties(self):
        for directory, record in self.parties:
            url = reverse(f"{directory}_status", args=[record.pk])
            self.assertRedirects(self.client.post(url, {"action": "deactivate"}), reverse(f"{directory}_list"))

    def test_dashboard_counts_match_active_directories_after_status_changes(self):
        # A second office counts separately, even with the same name and tax ID.
        MedicalServiceProvider.objects.create(
            name=self.provider.name, short_name=self.provider.short_name,
            address="Second office", tax_id=self.provider.tax_id,
        )
        for directory, record, label, total in (
            ("provider", self.provider, "Medical service providers", 2),
            ("insurance_company", self.insurer, "Insurance companies", 1),
            ("lawyer", self.lawyer, "Lawyers", 1),
        ):
            with self.subTest(directory=directory):
                url = reverse(f"{directory}_status", args=[record.pk])
                for action, expected in (("deactivate", total - 1), ("reactivate", total)):
                    self.client.post(url, {"action": action})
                    page = self.client.get(reverse(f"{directory}_list")).context["page"]
                    self.assertEqual(page.paginator.count, expected)
                    dashboard = self.client.get("/")
                    self.assertRegex(
                        dashboard.content.decode(), rf'{label}\s+<span class="directory-count">{expected}</span>',
                    )
                    self.assertEqual(dashboard.context["active_count"], 1)

    def test_confirm_and_reactivate_even_when_no_active_records_remain(self):
        closed = CaseForm(self.data).save()
        closed.close(actor=None, reason=None, other_reason="Paid", comment="")
        for directory, record in (*self.parties, ("lawyer", self.lawyer)):
            with self.subTest(directory=directory):
                status = reverse(f"{directory}_status", args=[record.pk])
                listing = reverse(f"{directory}_list")
                edit = reverse(f"{directory}_edit", args=[record.pk])
                self.assertTrue(record.is_active)
                self.assertContains(self.client.get(edit), status)
                page = self.client.get(status)
                self.assertContains(page, edit)
                self.assertContains(page, 'name="action" value="deactivate"')
                if record == self.lawyer:
                    self.assertIsNone(page.context["counts"])
                else:
                    self.assertContains(page, "1 active case</strong>")
                    self.assertContains(page, "1 closed case</span>")
                    self.assertContains(page, "Existing cases will stay unchanged")
                self.assertEqual(self.client.post(status, {}).status_code, 400)
                strict = Client(enforce_csrf_checks=True)
                with self.assertLogs("django.security.csrf", level="WARNING"):
                    self.assertEqual(strict.post(status, {"action": "deactivate"}).status_code, 403)
                record.refresh_from_db()
                self.assertTrue(record.is_active)
                for _ in range(2):
                    response = self.client.post(status, {"action": "deactivate"}, follow=True)
                    self.assertContains(response, 'name="show_status" value="inactive"')
                    self.assertNotContains(response, edit)
                    self.assertFalse(response.context["page"])
                record.refresh_from_db()
                self.assertFalse(record.is_active)
                self.assertContains(self.client.get(edit), 'value="reactivate"')
                submit = self.client.get if directory == "lawyer" else self.client.post
                for tab in ("inactive", "all"):
                    result = submit(listing, {"show_status": tab, "status": "active", "q": str(record).split()[0]})
                    self.assertEqual(list(result.context["page"]), [record])
                    self.assertContains(result, f'name="status" value="{tab}"')
                admin = reverse(f"admin:main_{record._meta.model_name}_change", args=[record.pk])
                self.assertNotContains(self.client.get(admin), 'name="is_active"')
                self.assertRedirects(self.client.post(status, {"action": "reactivate"}), listing)
                self.assertContains(self.client.get(listing), edit)
        self.assertTrue(CaseForm(self.data).is_valid())

    @override_settings(DEBUG=False)
    def test_counts_follow_case_access_even_though_directories_are_open(self):
        user = User.objects.create_user("staff", is_staff=True)
        for directory, record in self.parties:
            url = reverse(f"{directory}_status", args=[record.pk])
            self.client.logout()
            self.assertIsNone(self.client.get(url).context["counts"])
            self.client.force_login(user)
            for permission in ("add_case", "view_case", "change_case"):
                user.user_permissions.set([Permission.objects.get(codename=permission)])
                counts = self.client.get(url).context["counts"]
                self.assertEqual(counts, None if permission == "add_case" else {"active": 1, "closed": 0})

    def test_reject_inactive_assignments_but_keep_existing_links_and_protected_deletes(self):
        other = CaseForm(self.data).save()
        office = MedicalServiceProvider.objects.create(
            name="Second", short_name="Second", address="Other", tax_id="001234567",
        )
        insurer = InsuranceCompany.objects.create(short_name="ABC", address="Other", contact_name="Claims")
        insurer.names.create(name="ABC Insurance")
        replacement = {**self.data, "provider": office.pk, "insurance_company": insurer.pk}
        self.deactivate_parties()
        for url in (reverse("case_add"), reverse("admin:main_case_add")):
            page = self.client.get(url)
            self.assertNotContains(page, self.provider.short_name)
            self.assertNotContains(page, self.insurer.short_name)
            self.assertEqual(self.client.post(url, self.data).status_code, 200)
        self.assertEqual(Case.objects.count(), 2)
        self.assertRedirects(self.client.post(self.edit, replacement), self.detail)
        errors = self.client.post(self.edit, self.data).context["form"].errors
        self.assertEqual(set(errors), {"provider", "insurance_company"})
        for directory, record in self.parties:
            self.client.post(reverse(f"{directory}_delete", args=[record.pk]))
            record.refresh_from_db()
            self.assertFalse(record.is_active)
            self.assertEqual(record.cases.get(), other)

    def test_existing_mail_letters_and_case_lifecycle_with_inactive_parties(self):
        self.assign_label()
        version = self.master()
        before = generate_letter(self.case.pk, str(version.pk))
        original = read_document(before)
        self.deactivate_parties()
        for url in (self.edit, reverse("admin:main_case_change", args=[self.case.pk])):
            self.assertContains(self.client.get(url), "(inactive)", count=2)
        self.assertEqual(read_document(before), original)
        after = generate_letter(self.case.pk, str(version.pk))
        self.assertEqual(text(read_document(after)), text(original))
        self.assertNotIn("inactive", after.filename.lower())
        data = {**self.data, "mailing_revision": self.case.mailing.revision, "comments": "Follow up"}
        del data["insurance_company"]  # Disabled in the browser while the label is assigned.
        self.assertRedirects(self.client.post(self.edit, data), self.detail)
        self.assertRedirects(self.client.post(self.edit, {
            **data, "action": "close", "reason": "other", "other_reason": "Settled",
        }), self.detail)
        self.assertRedirects(self.client.post(reverse("case_reopen", args=[self.case.pk]), {
            "confirm": "yes", "closure_id": self.case.history.first().pk,
        }), self.edit)
        saved = Case.objects.get()
        self.assertEqual(saved.comments, "Follow up")
        self.assertEqual(saved.mailing_id, self.case.mailing_id)
        self.assertEqual((saved.provider, saved.insurance_company), (self.provider, self.insurer))
        self.assertEqual(saved.demand_letters.count(), 2)

    def test_independent_case_filters_keep_open_work_visible_by_default(self):
        office = MedicalServiceProvider.objects.create(
            name="New", short_name="New", address="West", tax_id="012345678",
        )
        insurer = InsuranceCompany.objects.create(short_name="New", address="East", contact_name="Alex")
        insurer.names.create(name="New Company")
        active_provider = CaseForm({**self.data, "provider": office.pk}).save()
        active_insurer = CaseForm({**self.data, "insurance_company": insurer.pk}).save()
        closed = CaseForm(self.data).save()
        closed.close(actor=None, reason=None, other_reason="Paid", comment="")
        self.deactivate_parties()
        listing = reverse("case_list")
        self.assertEqual(self.client.get("/").context["active_count"], 3)
        for params in ({}, {"provider_status": "", "insurer_status": ""}):
            response = self.client.get(listing, params)
            self.assertCountEqual(response.context["page"], [self.case, active_provider, active_insurer])
            self.assertContains(response, '<option value="all" selected>All</option>', count=2)
        for provider, insurer, expected in (
            ("active", "all", [active_provider]), ("all", "active", [active_insurer]),
            ("inactive", "inactive", [self.case]), ("active", "active", []),
        ):
            result = self.client.post(listing, {"provider_status": provider, "insurer_status": insurer})
            self.assertEqual(list(result.context["page"]), expected)
            self.assertContains(result, "Clear all")
        response = self.client.post(listing, {
            "provider_status": "inactive", "insurer_status": "inactive", "status": "closed",
            "provider_id": self.provider.pk, "insurer_id": self.insurer.pk, "q": "Doe", "sort": "balance",
        })
        self.assertEqual(list(response.context["page"]), [closed])
        self.assertContains(response, '<option value="inactive" selected>Inactive</option>', count=2)


class DirectoryMigrationTests(TransactionTestCase):
    def test_all_existing_records_start_active(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        previous = [("main", "0020_provider_short_name")]
        executor.migrate(previous)
        old = executor.loader.project_state(previous).apps
        office = old.get_model("main", "MedicalServiceProvider").objects.create(
            name="Clinic", short_name="Clinic", address="Example", tax_id="012345678",
        )
        insurer = old.get_model("main", "InsuranceCompany").objects.create(
            short_name="Sample", address="Example", contact_name="Claims",
        )
        lawyer = old.get_model("main", "Lawyer").objects.create(firm="Example Law", name="Alex")
        MigrationExecutor(connection).migrate(latest)
        for model, record in ((MedicalServiceProvider, office), (InsuranceCompany, insurer), (Lawyer, lawyer)):
            self.assertTrue(model.objects.get(pk=record.pk).is_active)
