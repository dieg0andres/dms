"""One global pre-suit demand master and independent, saved case letters."""

from contextlib import ExitStack
from datetime import date
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from .demand_docx import MAX_DOCX_SIZE, TemplateError, fill_template, validate_template
from .demand_files import read_document, schedule_pdf, store_document
from .lifecycle import with_stages
from .models import Case, CaseConflict, CertifiedMail, DemandLetter, DemandTemplate, InsuranceCompany, MedicalServiceProvider


def letter_date(generated_at=None):
    return timezone.localdate(generated_at, timezone=ZoneInfo("America/New_York"))


def case_values(case, names, today):
    def last_first(last, first, middle):
        return f"{last}, {first} {middle}".strip()

    patient = last_first(case.patient_last_name, case.patient_first_name, case.patient_middle_name)
    holder = patient if case.policyholder_is_patient else last_first(
        case.policyholder_last_name, case.policyholder_first_name, case.policyholder_middle_name,
    )
    return {
        "DATE": f"{today:%B} {today.day}, {today.year}",
        "INSURANCE COMPANY NAMES": "\n".join(names),
        "INSURANCE COMPANY CONTACT NAME": case.insurance_company.contact_name,
        "INSURANCE COMPANY ADDRESS": case.insurance_company.address,
        "POLICY HOLDER LAST NAME, FIRST NAME": holder,
        "CLAIM / POLICY NUMBER": case.claim_number,
        "PATIENT LAST NAME, FIRST NAME": patient,
        "MEDICAL SERVICE PROVIDER NAME": case.provider.name,
        "MEDICAL SERVICE PROVIDER TAX ID": case.provider.tax_id,
        "PROVIDER CHARGE": f"{case.provider_charge:,.2f}",
        "AMOUNT PAID": f"{case.total_benefits_paid:,.2f}",
        "BALANCE": f"{case.balance:,.2f}",
        "SERVICE START DATE": case.service_start.strftime("%m/%d/%Y"),
        "SERVICE END DATE": case.service_end.strftime("%m/%d/%Y"),
        "CERTIFIED MAIL TRACKING NUMBER": case.tracking_number,
    }


def sample_values():
    # Unsaved instances use the same balance calculation and formatting as a live case.
    sample = Case(
        provider=MedicalServiceProvider(name="Sample Medical Center", short_name="Sample", tax_id="000000000"),
        insurance_company=InsuranceCompany(
            short_name="Sample", contact_name="Sample Claims Team",
            address="100 Example Avenue\nSample City, FL 00000",
        ),
        patient_first_name="Jamie", patient_last_name="Example", policyholder_is_patient=True,
        claim_number="SAMPLE-123", service_start=date(2026, 2, 2), service_end=date(2026, 2, 9),
        provider_charge=Decimal("1500.00"), amount_paid=Decimal("400.00"),
        mailing=CertifiedMail(number="0" * 22),
    )
    return case_values(sample, ["Sample Insurance Company", "Sample Insurance Group"], letter_date())


def upload_template(upload):
    if not upload.name.lower().endswith(".docx"):
        raise TemplateError("Choose a Word document saved as .docx.")
    if upload.size > MAX_DOCX_SIZE:
        raise TemplateError("Choose a Word document of 10 MB or less.")
    data = upload.read()
    validate_template(data)
    return store_document(DemandTemplate(filename=upload.name), data)


def activate_template(version):
    # Recheck the file before replacing the active version, including on restore.
    validate_template(read_document(version))
    with transaction.atomic():
        DemandTemplate.objects.filter(active=True).update(active=False)
        DemandTemplate.objects.filter(pk=version.pk).update(active=True, activated_at=timezone.now())


def generate_letter(case_id, expected_version, *, expected_revision=None):
    today = letter_date()
    letter = None
    try:
        with transaction.atomic():
            # Take the SQLite writer slot before reading the current case and master.
            Case.update_active(case_id, psd_generated_date=today)
            case = with_stages(Case.objects.select_related("insurance_company", "provider", "mailing")).get(pk=case_id)
            if expected_revision is not None and case.generation_revision != expected_revision:
                raise CaseConflict("The case or mailing changed. Reload the case before generating a PSD.")
            if case.recommendation == Case.Recommendation.RESEND:
                if case.response_at:
                    raise CaseConflict("A response has arrived. Review the resend recommendation.")
                if not case.preparing_resend:
                    raise CaseConflict("Assign a replacement tracking number first.")
            if not case.mailing_id:
                raise CaseConflict("Assign a certified mail tracking number before generating a demand letter.")
            version = DemandTemplate.objects.filter(active=True).first()
            if not version or str(version.pk) != expected_version:
                raise TemplateError("The active template changed. Review the current version and try again.")
            names = list(case.insurance_company.names.values_list("name", flat=True))
            if not names or any(not name.strip() for name in names):
                raise TemplateError("Add an official name to the insurance company before generating a letter.")
            data = fill_template(read_document(version), case_values(case, names, today))
            letter = store_document(DemandLetter(case=case, template=version), data)
            # Invalidate open sent-date and cancellation reviews even on the same day.
            Case.update_active(case_id, updated_at=timezone.now())
            schedule_pdf(letter)
    except Exception:
        # The outer transaction itself can fail to commit after the file is written.
        if letter is not None:
            letter.file.delete(save=False)
        raise
    return letter


def delete_letter(letter):
    """Remove one generation and keep the case date in sync with its remaining letters."""
    with ExitStack() as rollback:
        # Own the commit so a failed unlink rolls back SQLite and a failed
        # commit can restore the same private file before returning.
        with transaction.atomic(durable=True):
            # Acquire the writer slot before fetching the file names. The PDF
            # may have finished since the confirmation page or POST lookup.
            Case.update_active(letter.case_id, psd_generated_date=None, updated_at=timezone.now())
            letters = DemandLetter.objects.filter(case_id=letter.case_id)
            current = letters.get(pk=letter.pk, file=letter.file.name)
            if current.canceled_at or (
                current.tracking_number != current.case.tracking_number and current.deliveries.exists()
            ):
                raise CaseConflict("Canceled and archived PSDs are kept in the mailing history.")
            current.delete()
            latest = letters.order_by("-generated_at", "-pk").values_list("generated_at", flat=True).first()
            if latest:
                Case.objects.filter(pk=letter.case_id).update(psd_generated_date=letter_date(latest))

            for field, pdf in ((current.file, False), (current.pdf_file, True)):
                if not field:
                    continue
                try:
                    data = read_document(current, pdf=pdf)
                except FileNotFoundError:
                    continue  # Clean up the other file even if one is missing.
                field.storage.delete(field.name)
                rollback.callback(field.storage.save, field.name, ContentFile(data))
        rollback.pop_all()
