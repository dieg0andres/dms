"""Combine only the checked cases' latest saved PSDs for one print preview."""

from io import BytesIO

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from .certified_mail import mailing_groups
from .demand_docx import TemplateError
from .demand_files import letter_pdf
from .demand_pdf import PDFConversionError
from .models import Case, CaseConflict, DemandLetter


def print_selection(cases):
    for case in cases:
        if reason := case.sent_blocker(printing=True):
            raise CaseConflict(reason)

    missing = 0
    selected = []
    for envelope, checked, additional in mailing_groups(cases):
        missing += len(additional)
        for case in checked:
            if case.saved_tracking != str(envelope):
                raise CaseConflict(
                    f"{case.patient_name} ({case.case_number}) — The latest PSD has a different or missing "
                    "tracking number. Generate a new letter before printing."
                )
            selected.append(case)
    return selected, missing


def print_psds(cases):
    selected, missing = print_selection(cases)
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
    # Conversion may take seconds. Recheck the shared envelopes, including
    # responses on unchecked members, before releasing the combined PDF.
    current = Case.objects.with_envelopes().in_bulk([case.pk for case in cases])
    refreshed, missing = print_selection([current[case.pk] for case in cases if case.pk in current])
    if [c.saved_letter_id for c in refreshed] != [c.saved_letter_id for c in selected]:
        raise CaseConflict("The saved letters changed. Review the cases before printing.")
    return output.getvalue(), missing
