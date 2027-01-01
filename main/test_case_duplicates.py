from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from .forms import CaseForm
from .models import Case, InsuranceCompany, MedicalServiceProvider
from .test_case_documents import pdf


@override_settings(DEBUG=True)
class DuplicateCaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.office = MedicalServiceProvider.objects.create(
            name="Sample Center", short_name="Center", address="East", tax_id="000000001",
        )
        insurer = InsuranceCompany.objects.create(short_name="Acorn", address="North", contact_name="Sam")
        insurer.names.create(name="Acorn Insurance")
        cls.data = {
            "provider": cls.office.pk, "insurance_company": insurer.pk, "claim_number": "A-101",
            "patient_first_name": "María", "patient_middle_name": "Jo", "patient_last_name": "De León",
            "policyholder_is_patient": "on", "date_of_loss": "2026-01-01",
            "service_start": "2026-01-02", "service_end": "2026-01-03",
            "provider_charge": "100.00", "amount_paid": "20.50", "comments": "Example <script> only",
        }
        cls.saved = CaseForm(cls.data).save()
        cls.detail = reverse("case_detail", args=[cls.saved.pk])
        cls.add = reverse("case_add")
        cls.check = reverse("case_duplicate_check")

    def setUp(self):
        self.client = Client(HTTP_HOST="localhost")
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=self.root))

    def test_review_uses_the_full_name_office_and_loss_date_only(self):
        other = InsuranceCompany.objects.create(short_name="Pine", address="South", contact_name="Lee")
        other.names.create(name="Pine Mutual")
        data = {
            **self.data, "patient_first_name": "  MARI\u0301A ", "patient_middle_name": "jo",
            "patient_last_name": "de   LEÓN", "insurance_company": other.pk, "claim_number": "B-202",
            "service_start": "2026-01-03", "comments": "Draft",
        }
        response = self.client.post(self.check, data)
        self.assertIn("no-store", response["Cache-Control"])
        for text in ("Possible duplicate", self.saved.case_name, self.saved.case_number, self.saved.patient_name,
                     f'href="{self.detail}"', "Acorn", "A-101", "$79.50", "Example &lt;script&gt; only",
                     "Cancel adding this new case", "Continue adding this new case"):
            self.assertContains(response, text)
        self.assertNotContains(response, "<script>")
        self.assertNotContains(response, "Edit case")
        self.assertEqual(Case.objects.count(), 1)
        self.assertEqual(self.saved.history.count(), 1)

    def test_any_difference_in_the_key_allows_normal_creation(self):
        second = MedicalServiceProvider.objects.create(
            name=self.office.name, short_name=self.office.short_name, address="West", tax_id=self.office.tax_id,
        )
        for changes in (
            {"patient_first_name": "Marie"}, {"patient_middle_name": ""}, {"patient_last_name": "De Leon"},
            {"provider": second.pk}, {"date_of_loss": "2025-12-31"},
        ):
            with self.subTest(changes=changes):
                data = {**self.data, **changes}
                self.assertEqual(self.client.post(self.check, data).status_code, 204)
                self.assertEqual(self.client.post(self.add, data).status_code, 302)
        self.assertEqual(Case.objects.count(), 6)

    def test_direct_save_waits_for_confirmation_before_storing_case_and_files(self):
        data = {**self.data, "comments": "Unsaved draft", "claim_number": "B-202"}
        result = self.client.post(self.add, {**data, "ledger": pdf()})
        self.assertContains(result, "Possible duplicate")
        self.assertContains(result, "Choose your files again")
        self.assertNotContains(result, 'name="confirm_duplicate"')
        self.assertContains(result, "Unsaved draft")
        self.assertEqual(Case.objects.count(), 1)
        self.assertFalse(list(self.root.iterdir()))
        revision = self.client.post(self.check, data).context["review"]["revision"]
        response = self.client.post(self.add, {**data, "confirm_duplicate": revision, "ledger": pdf()})
        created = Case.objects.get(claim_number="B-202")
        self.assertRedirects(response, reverse("case_detail", args=[created.pk]))
        self.assertEqual(created.comments, "Unsaved draft")
        with created.documents.get().file.open("rb") as uploaded:
            self.assertEqual(uploaded.read(), pdf().read())
        self.assertEqual(created.history.count(), 1)
        self.assertEqual(Case.objects.count(), 2)
        self.assertFalse(self.saved.documents.exists())

    def test_all_matches_including_closed_cases_and_changed_set_on_continue(self):
        data = {**self.data, "action": "add_another"}
        first = self.client.post(self.check, data)
        self.assertContains(first, 'name="action" value="add_another"')
        confirmed = {**data, "confirm_duplicate": first.context["review"]["revision"]}
        self.assertEqual(self.client.post(self.check, confirmed).status_code, 204)
        other = CaseForm(self.data).save()
        other.close(actor=None, reason=None, other_reason="Resolved", comment="")
        self.assertContains(self.client.post(self.check, confirmed), other.case_number)
        stale = self.client.post(self.add, confirmed)
        self.assertContains(stale, self.saved.case_number)
        self.assertContains(stale, other.case_number)
        self.assertContains(stale, "Closed")
        self.assertContains(stale, f'href="{reverse("case_detail", args=[other.pk])}"')
        self.assertEqual(Case.objects.count(), 2)
        response = self.client.post(self.add, {**data, "confirm_duplicate": stale.context["review"]["revision"]})
        self.assertRedirects(response, self.add)
        self.assertEqual(Case.objects.count(), 3)
        self.assertRedirects(self.client.post(reverse("case_edit", args=[self.saved.pk]), self.data), self.detail)

    def test_invalid_forms_and_non_confirmations_cannot_create_a_duplicate(self):
        invalid = self.client.post(self.add, {**self.data, "claim_number": ""})
        self.assertIn("claim_number", invalid.context["form"].errors)
        forged = self.client.post(self.add, {**self.data, "confirm_duplicate": "yes"})
        self.assertContains(forged, "Possible duplicate")
        self.assertEqual(Case.objects.count(), 1)

    @override_settings(DEBUG=False)
    def test_check_requires_post_csrf_and_both_case_permissions(self):
        user = User.objects.create_user("intake", is_staff=True)
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.check).status_code, 405)
        for permission in ("view_case", "add_case"):
            user.user_permissions.set([Permission.objects.get(codename=permission)])
            self.assertEqual(self.client.post(self.check, self.data).status_code, 403)
        self.assertNotContains(self.client.get(self.add), self.check)
        user.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.assertContains(self.client.post(self.check, self.data), self.saved.case_number)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        strict.force_login(user)
        self.assertEqual(strict.post(self.check, self.data).status_code, 403)
