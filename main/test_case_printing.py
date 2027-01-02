from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.test import Client, TestCase, override_settings
from pypdf import PdfReader, PdfWriter

from .demand_files import letter_pdf
from .demand_pdf import PDFConversionError
from .demands import generate_letter
from .models import Case, DemandLetter
from .test_case_sending import CaseSelectionFixtures


def pdf_bytes(*widths):
    writer = PdfWriter()
    for width in widths:
        writer.add_blank_page(width=width, height=792)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@override_settings(DEBUG=True)
class CasePrintingTests(CaseSelectionFixtures, TestCase):
    def batch(self, *cases, **filters):
        return self.client.post(self.listing, {
            "print_psds": "yes", "selected": [c.pk for c in cases], **filters,
        })

    def test_print_groups_latest_saved_letters_in_table_order_and_keeps_sent_action_separate(self):
        other = self.another()
        shared = self.another(shared=True)
        latest = generate_letter(self.case.pk, self.version)
        # Page widths identify the source and order without relying on font rendering.
        for letter, widths in [(self.letter, [555]), (latest, [601, 602]),
                               (other.demand_letters.get(), [603]), (shared.demand_letters.get(), [604])]:
            with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(*widths)):
                letter_pdf(letter)
        files = set(self.root.rglob("*"))
        before = list(Case.objects.values())
        letters = list(DemandLetter.objects.values())
        with patch("main.demand_files.convert_to_pdf", side_effect=AssertionError):
            result = self.batch(self.case, shared, other, order="-created")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result["Content-Type"], "application/pdf")
        self.assertIn("no-store", result["Cache-Control"])
        self.assertEqual(result["X-Unselected-Envelope-Cases"], "0")
        pdf = PdfReader(BytesIO(result.content), strict=True)
        self.assertEqual([p.mediabox.width for p in pdf.pages], [604, 601, 602, 603])
        self.assertEqual(pdf.viewer_preferences.duplex, "/Simplex")
        self.assertEqual(set(self.root.rglob("*")), files)
        self.assertEqual(list(Case.objects.values()), before)
        self.assertEqual(list(DemandLetter.objects.values()), letters)

        data = {"selected": [self.case.pk, shared.pk, other.pk]}
        review = self.client.post(self.listing, {**data, "review_sent": "yes"})
        data["confirm_sent"] = review.context["review"]["revision"]
        self.assertEqual(self.client.post(self.listing, {**data, "print_psds": "yes"}).status_code, 400)
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())
        self.assertContains(self.client.post(self.listing, data), "Marked PSD as sent for 3 cases")

    def test_sent_review_matches_print_order_across_and_within_envelopes(self):
        other = self.another()
        shared = self.another(shared=True)
        last = self.another()
        cases = [self.case, other, shared, last]
        for case in cases:
            with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(600 + case.pk)):
                letter_pdf(case.demand_letters.get())

        # Post the same selection each time. Only the table sort changes.
        for order, expected in [
            ("created", [self.case, shared, other, last]),
            ("-created", [last, shared, self.case, other]),
        ]:
            with self.subTest(order=order):
                pdf = PdfReader(BytesIO(self.batch(*cases, order=order).content))
                self.assertEqual([p.mediabox.width for p in pdf.pages], [600 + c.pk for c in expected])
                review = self.client.post(self.listing, {
                    "review_sent": "yes", "selected": [c.pk for c in cases], "order": order,
                })
                dialog = review.content.decode().split('class="sent-envelopes"', 1)[1].split("</dialog>", 1)[0]
                positions = [dialog.index(c.case_number) for c in expected]
                self.assertEqual(positions, sorted(positions))

    def test_hidden_members_warn_but_are_never_printed_and_missing_pdf_uses_saved_word(self):
        shared = self.another(shared=True)
        with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(612)) as convert:
            response = self.batch(self.case, q="Jamie")
        convert.assert_called_once_with(Path(self.letter.file.path).read_bytes())
        self.assertEqual(response["X-Unselected-Envelope-Cases"], "1")
        self.assertEqual(len(PdfReader(BytesIO(response.content)).pages), 1)
        self.assertFalse(shared.demand_letters.get().pdf_file)
        self.assertEqual(self.batch(self.case, shared, q="Jamie").status_code, 409)
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_missing_or_mismatched_tracking_stops_before_preparing_any_pdf(self):
        other = self.another()
        with patch("main.case_printing.letter_pdf") as prepare:
            for tracking in (None, "", "0000 0000 0000 0000 0000 00"):
                DemandLetter.objects.filter(pk=self.letter.pk).update(tracking_number=tracking)
                response = self.batch(other, self.case)
                self.assertEqual(response.status_code, 409)
                self.assertIn(self.case.case_number, response.json()["error"])
                self.assertIn("tracking number", response.json()["error"])
            prepare.assert_not_called()

    def test_failed_conversion_missing_file_or_invalid_pdf_never_returns_a_partial_batch(self):
        other = self.another()
        with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(600)):
            letter_pdf(other.demand_letters.get())
        for failure in (PDFConversionError("Failed"), FileNotFoundError(), b"not a PDF", pdf_bytes()):
            with self.subTest(failure=type(failure)), patch(
                "main.case_printing.letter_pdf", side_effect=[pdf_bytes(600), failure],
            ):
                response = self.batch(other, self.case)
                self.assertEqual(response.status_code, 409)
                self.assertIn(self.case.case_number, response.json()["error"])
                self.assertIn("no-store", response["Cache-Control"])
        self.assertFalse(Case.objects.exclude(psd_sent_date=None).exists())

    def test_replacement_generated_during_batch_print_discards_the_outdated_pdf(self):
        def replace_during_conversion(letter):
            generate_letter(letter.case_id, self.version)
            return pdf_bytes(612)

        with patch("main.case_printing.letter_pdf", side_effect=replace_during_conversion):
            result = self.batch(self.case)
        self.assertEqual(result.status_code, 409)
        self.assertIn("saved letters changed", result.json()["error"])
        self.assertEqual(self.case.demand_letters.count(), 2)
        self.assertFalse(self.case.deliveries.exists())

    def test_missing_pdfs_are_cached_one_at_a_time_and_selection_is_rechecked(self):
        other = self.another()
        with patch("main.demand_files.convert_to_pdf", side_effect=[pdf_bytes(610), pdf_bytes(611)]) as convert:
            waiting = self.batch(self.case, other)
            self.assertEqual(waiting.status_code, 202)
            self.assertEqual(waiting.content, b"")
            self.assertEqual(convert.call_count, 1)
            self.assertEqual(self.batch(self.case, other, q="Jamie").status_code, 409)
            result = self.batch(self.case, other)
            self.assertEqual(convert.call_count, 2)
        self.assertEqual([p.mediabox.width for p in PdfReader(BytesIO(result.content)).pages], [610, 611])

    def test_select_all_current_page_and_print_page_two(self):
        for _ in range(100):
            self.another()
        first_page = list(Case.objects.all()[:100])
        with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(612)):
            for letter in DemandLetter.objects.all():
                letter_pdf(letter)
        self.assertEqual(self.batch(self.case).status_code, 409)
        self.assertEqual(len(PdfReader(BytesIO(self.batch(*first_page).content)).pages), 100)
        self.assertEqual(len(PdfReader(BytesIO(self.batch(self.case, current_page=2).content)).pages), 1)

    def test_only_eligible_rows_on_the_current_page_can_print(self):
        sent = self.another()
        Case.objects.filter(pk=sent.pk).update(psd_sent_date="2026-01-02")
        closed = self.another()
        closed.close(actor=None, reason=None, other_reason="Done", comment="")
        missing = self.another(letter=False)
        for cases in ([], [self.case, self.case], [closed], [sent], [missing]):
            self.assertEqual(self.batch(*cases, status="all").status_code, 409)
        self.another(shared=True, letter=False)
        self.assertIn("Another case", self.batch(self.case).json()["error"])

    def test_edit_access_and_csrf_required_for_batch_printing(self):
        page = self.client.get(self.listing)
        self.assertContains(page, "Print PSDs", count=1)
        self.assertContains(page, "print_letter.js", count=1)
        self.assertContains(page, "Mark PSD as sent", count=1)
        strict = Client(HTTP_HOST="localhost", enforce_csrf_checks=True)
        with self.assertLogs("django.security.csrf", level="WARNING"):
            self.assertEqual(strict.post(self.listing, {"print_psds": "yes", "selected": self.case.pk}).status_code, 403)
        reader = User.objects.create_user("reader", is_staff=True)
        reader.user_permissions.add(Permission.objects.get(codename="view_case"))
        self.client.force_login(reader)
        with self.settings(DEBUG=False):
            self.assertNotContains(self.client.get(self.listing), "Print PSDs")
            self.assertEqual(self.batch(self.case).status_code, 403)
            reader.user_permissions.add(Permission.objects.get(codename="change_case"))
            with patch("main.demand_files.convert_to_pdf", return_value=pdf_bytes(612)):
                self.assertEqual(self.batch(self.case).status_code, 200)
