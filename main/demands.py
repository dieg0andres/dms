"""One global pre-suit demand master and independent, immutable case letters."""

from datetime import date
from decimal import Decimal
from hashlib import sha256
from zoneinfo import ZoneInfo

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from .demand_docx import DEPARTMENT_FIELD, MAX_DOCX_SIZE, TemplateError, fill_template, validate_template
from .models import Case, DemandLetter, DemandTemplate, InsuranceCompany, MedicalServiceProvider


def letter_date():
    return timezone.localdate(timezone=ZoneInfo("America/New_York"))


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
        DEPARTMENT_FIELD: case.insurance_company.department.strip(),
        "INSURANCE COMPANY ADDRESS": case.insurance_company.address,
        "POLICY HOLDER LAST NAME, FIRST NAME": holder,
        "CLAIM / POLICY NUMBER": case.claim_number,
        "PATIENT LAST NAME, FIRST NAME": patient,
        "MEDICAL SERVICE PROVIDER NAME": case.provider.name,
        "MEDICAL SERVICE PROVIDER TAX ID": case.provider.tax_id,
        "PROVIDER CHARGE": f"{case.provider_charge:,.2f}",
        "AMOUNT PAID": f"{case.amount_paid:,.2f}",
        "BALANCE": f"{case.balance:,.2f}",
        "SERVICE START DATE": case.service_start.strftime("%m/%d/%Y"),
        "SERVICE END DATE": case.service_end.strftime("%m/%d/%Y"),
        "CERTIFIED MAIL TRACKING NUMBER": case.tracking_number or "________________________",
    }


def sample_values():
    # Unsaved instances use the same balance calculation and formatting as a live case.
    sample = Case(
        provider=MedicalServiceProvider(name="Sample Medical Center", tax_id="000000000"),
        insurance_company=InsuranceCompany(
            short_name="Sample", contact_name="Sample Claims Team", department="PIP Benefits",
            address="100 Example Avenue\nSample City, FL 00000",
        ),
        patient_first_name="Jamie", patient_last_name="Example", policyholder_is_patient=True,
        claim_number="SAMPLE-123", service_start=date(2026, 2, 2), service_end=date(2026, 2, 9),
        provider_charge=Decimal("1500.00"), amount_paid=Decimal("400.00"),
        tracking_number="SAMPLE 0000 0000 0000 0000",
    )
    return case_values(sample, ["Sample Insurance Company", "Sample Insurance Group"], letter_date())


def read_document(record):
    with record.file.open("rb") as source:
        data = source.read(record.size + 1)
    if len(data) != record.size or sha256(data).hexdigest() != record.sha256:
        raise TemplateError("The saved file has changed. Restore it from a verified backup.")
    return data


def store_document(record, data):
    """Insert before writing so the paired SQLite/file backup cannot split a save."""
    record.size = len(data)
    record.sha256 = sha256(data).hexdigest()
    try:
        with transaction.atomic():
            record.save(force_insert=True)
            record.file.save("document.docx", ContentFile(data), save=False)
            record.save(update_fields=["file"])
    except Exception:
        if record.file:
            record.file.delete(save=False)
        raise
    return record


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


def generate_letter(case_id, expected_version):
    today = letter_date()
    letter = None
    try:
        with transaction.atomic():
            # Take the SQLite writer slot before reading the current case and master.
            Case.objects.filter(pk=case_id).update(psd_generated_date=today)
            case = Case.objects.select_related("insurance_company", "provider").get(pk=case_id)
            version = DemandTemplate.objects.filter(active=True).first()
            if not version or str(version.pk) != expected_version:
                raise TemplateError("The active template changed. Review the current version and try again.")
            names = list(case.insurance_company.names.values_list("name", flat=True))
            if not names or any(not name.strip() for name in names):
                raise TemplateError("Add an official name to the insurance company before generating a letter.")
            data = fill_template(read_document(version), case_values(case, names, today))
            letter = store_document(DemandLetter(case=case, template=version), data)
    except Exception:
        # The outer transaction itself can fail to commit after the file is written.
        if letter is not None:
            letter.file.delete(save=False)
        raise
    return letter
