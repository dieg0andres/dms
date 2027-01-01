"""Combine only the checked cases' latest saved PSDs for one print preview."""

from io import BytesIO

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from .demand_docx import TemplateError
from .demand_files import letter_pdf
from .demand_pdf import PDFConversionError
from .models import CaseConflict, DemandLetter


def print_psds(cases):
    # Keep the list order, moving members of the same envelope together.
    groups = {}
    for case in cases:
        if reason := case.sent_blocker():
            raise CaseConflict(f"{case.patient_name} ({case.case_number}) — {reason}")
        groups.setdefault(case.mailing_id, []).append(case)

    missing = 0
    selected = []
    for group in groups.values():
        members = {m.pk: m for m in group[0].mailing.members}
        missing += len(members) - len(group)
        for case in group:
            member = members.get(case.pk)
            if not member:
                raise CaseConflict("The envelope changed. Review the current cases and try again.")
            if member.saved_tracking != case.tracking_number:
                raise CaseConflict(
                    f"{case.patient_name} ({case.case_number}) — The latest PSD has a different or missing "
                    "tracking number. Generate a new letter before printing."
                )
            selected.append(member)

    letters = DemandLetter.objects.in_bulk([case.saved_letter_id for case in selected])
    pending = sum(not letter.pdf_file for letter in letters.values())
    writer = PdfWriter()
    # Some viewers honor this preference. Still remind users to check Chrome.
    writer.create_viewer_preferences().duplex = "/Simplex"
    for case in selected:
        letter = letters.get(case.saved_letter_id)
        label = f"{case.patient_name} ({case.case_number})"
        if not letter or letter.case_id != case.pk:
            raise CaseConflict(f"{label} — The saved letter changed. Review the case and try again.")
        try:
            # A single Word conversion can take 20s. Cache at most one per
            # request, then let the list retry without opening a partial PDF.
            if pending > 1:
                if letter.pdf_file:
                    continue
                letter_pdf(letter)
                return None, missing
            pdf = PdfReader(BytesIO(letter_pdf(letter)), strict=True)
            if not pdf.pages:
                raise CaseConflict(f"{label} — The saved PDF has no pages.")
            writer.append(pdf, import_outline=False)
        except (DemandLetter.DoesNotExist, OSError, TemplateError, PDFConversionError,
                PyPdfError, ValueError, KeyError, IndexError) as exc:
            raise CaseConflict(
                f"{label} — Could not prepare the latest PSD. Check the saved letter and try again."
            ) from exc

    output = BytesIO()
    try:
        writer.write(output)
    except (PyPdfError, ValueError, OSError) as exc:
        raise CaseConflict("Could not combine the PSDs. Try printing the letters individually.") from exc
    return output.getvalue(), missing
