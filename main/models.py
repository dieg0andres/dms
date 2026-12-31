import re
import uuid
from contextlib import ExitStack
from decimal import Decimal
from functools import partial
from hashlib import sha256
from pathlib import Path

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models.functions import Length, Lower, Trim
from django.db.models.lookups import GreaterThan
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.utils import timezone

from .letter_filenames import demand_letter_filename


def normalize_tax_id(value):
    value = str(value).strip()
    if not re.fullmatch(r"[0-9]{2}-?[0-9]{7}|[0-9]{3}-[0-9]{2}-[0-9]{4}", value):
        raise ValidationError({"tax_id": "Enter a nine-digit tax ID with or without hyphens."})
    return value.replace("-", "")


class MedicalServiceProvider(models.Model):
    name = models.CharField(max_length=200)
    address = models.TextField(max_length=500)
    tax_id = models.CharField(
        "Tax ID", max_length=11, help_text="Nine digits, with or without hyphens."
    )
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)

    class Meta:
        ordering = ["name", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["name", "address", "tax_id"],
                name="unique_provider_office",
                violation_error_message="A provider with this name, address and tax ID already exists.",
            )
        ]

    def __str__(self):
        return self.name

    @property
    def masked_tax_id(self):
        return f"••••• {self.tax_id[-4:]}"

    def clean(self):
        super().clean()
        if self.tax_id:
            self.tax_id = normalize_tax_id(self.tax_id)

    def save(self, *args, **kwargs):
        # Direct ORM writes can bypass ModelForm validation.
        self.tax_id = normalize_tax_id(self.tax_id)
        return super().save(*args, **kwargs)


class Lawyer(models.Model):
    firm = models.CharField(max_length=200)
    name = models.CharField(max_length=200)
    phone = models.CharField("Phone number", max_length=32, blank=True)
    email = models.EmailField(blank=True)
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)

    class Meta:
        ordering = [Lower("name"), Lower("firm"), "pk"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(firm="") & ~models.Q(name=""),
                name="lawyer_has_firm_and_name",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.firm})"


class InsuranceCompany(models.Model):
    short_name = models.CharField(max_length=200)
    address = models.TextField(max_length=500)
    contact_name = models.CharField("Official contact name", max_length=200)
    phone = models.CharField("Official contact phone number", max_length=32, blank=True)
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)

    class Meta:
        verbose_name_plural = "insurance companies"
        constraints = [
            models.CheckConstraint(condition=~models.Q(short_name=""), name="insurer_has_short_name"),
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("contact_name")), 0), name="insurer_has_official_contact",
            ),
        ]

    def __str__(self):
        return self.short_name


class InsuranceCompanyName(models.Model):
    company = models.ForeignKey(InsuranceCompany, related_name="names", on_delete=models.CASCADE)
    name = models.CharField("Official name", max_length=200)

    class Meta:
        verbose_name = "official company name"
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                "company", Lower(Trim("name")),
                name="unique_insurance_company_name",
            ),
        ]

    def __str__(self):
        return self.name


class DirectoryContact(models.Model):
    name = models.CharField(max_length=200)
    phone = models.CharField("Phone number", max_length=32, blank=True)
    email = models.EmailField("Email", blank=True)
    position = models.CharField(max_length=200, blank=True)

    class Meta:
        abstract = True
        ordering = ["pk"]

    def __str__(self):
        return self.name


class MedicalServiceProviderContact(DirectoryContact):
    provider = models.ForeignKey(MedicalServiceProvider, related_name="contacts", on_delete=models.CASCADE)

    class Meta(DirectoryContact.Meta):
        verbose_name = "provider contact"
        constraints = [
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("name")), 0), name="provider_contact_has_name",
            ),
        ]


class InsuranceCompanyPersonalContact(DirectoryContact):
    company = models.ForeignKey(InsuranceCompany, related_name="personal_contacts", on_delete=models.CASCADE)

    class Meta(DirectoryContact.Meta):
        verbose_name = "personal contact"
        constraints = [
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("name")), 0), name="insurer_personal_contact_has_name",
            ),
        ]


class ClosureReason(models.Model):
    name = models.CharField("Reason", max_length=150)
    retired = models.BooleanField(default=False)

    class Meta:
        verbose_name = "case closure reason"
        ordering = [Lower("name"), "pk"]
        constraints = [
            models.UniqueConstraint(
                Lower(Trim("name")), name="unique_closure_reason",
                violation_error_message="This reason already exists. Check the retired reasons, too.",
            ),
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("name")), 0), name="nonempty_closure_reason",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        super().clean()
        self.name = self.name.strip()
        if self.name.casefold() == "other":
            raise ValidationError({"name": "Other is reserved for a one-time explanation."})


class CaseConflict(PermissionDenied):
    """The case is no longer in the state required for this operation."""


def actor_name(user):
    return user.get_username() if user and user.is_authenticated else ""


class Case(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CLOSED = "closed", "Closed"

    CHARGE_CAP = Decimal("10000.00")

    # SQLite assigns the ID and formats its public reference in the same insert.
    # Width is a minimum, so numbers continue past 999999 without wrapping.
    case_number = models.GeneratedField(
        expression=models.Func(models.Value("DMS-%06d"), models.F("id"), function="PRINTF"),
        output_field=models.CharField(max_length=24),
        db_persist=True,
        unique=True,
    )
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)
    status = models.CharField(max_length=6, choices=Status, default=Status.ACTIVE, editable=False, db_index=True)
    provider = models.ForeignKey(
        MedicalServiceProvider, verbose_name="Medical service provider",
        related_name="cases", on_delete=models.PROTECT,
    )
    insurance_company = models.ForeignKey(
        InsuranceCompany, related_name="cases", on_delete=models.PROTECT,
    )
    patient_first_name = models.CharField("First name", max_length=100)
    patient_last_name = models.CharField("Last name", max_length=100)
    patient_middle_name = models.CharField("Middle name / other", max_length=150, blank=True)
    policyholder_is_patient = models.BooleanField("Same as patient", default=False)
    policyholder_first_name = models.CharField("First name", max_length=100, blank=True)
    policyholder_last_name = models.CharField("Last name", max_length=100, blank=True)
    policyholder_middle_name = models.CharField("Middle name / other", max_length=150, blank=True)
    claim_number = models.CharField("Claim / policy number", max_length=100)
    date_of_loss = models.DateField()
    service_start = models.DateField("Service start date")
    service_end = models.DateField("Service end date")
    provider_charge = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(0)],
    )
    amount_paid = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(0)],
    )
    comments = models.TextField(blank=True)
    tracking_number = models.CharField("Certified mail tracking number", max_length=100, blank=True)
    psd_generated_date = models.DateField(
        "Pre-suit demand generated date", null=True, blank=True, editable=False,
    )
    psd_sent_date = models.DateField("Pre-suit demand sent date", null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=["active", "closed"]), name="valid_case_status"),
            models.CheckConstraint(
                condition=models.Q(service_end__gte=models.F("service_start")),
                name="case_valid_service_range",
            ),
            models.CheckConstraint(
                condition=models.Q(provider_charge__gte=0, amount_paid__gte=0),
                name="case_nonnegative_amounts",
            ),
            models.CheckConstraint(
                condition=models.Q(policyholder_is_patient=True) | (
                    ~models.Q(policyholder_first_name="") & ~models.Q(policyholder_last_name="")
                ),
                name="case_has_policyholder",
            ),
        ]

    def __str__(self):
        return self.case_number if self.pk else "New case"

    @property
    def is_closed(self):
        return self.status == self.Status.CLOSED

    @classmethod
    def update_active(cls, pk, **changes):
        # Take the SQLite writer slot and check the status in the same statement.
        # A page opened before closure cannot overwrite it with a stale instance.
        if not cls.objects.filter(pk=pk, status=cls.Status.ACTIVE).update(**changes):
            if not cls.objects.filter(pk=pk).exists():
                raise cls.DoesNotExist
            raise CaseConflict("This case is closed. Reopen it before making changes.")

    @transaction.atomic
    def save(self, *args, actor=None, **kwargs):
        adding = self._state.adding
        if not adding:
            if self.is_closed:
                raise CaseConflict("Reopen this case before making changes.")
            self.update_active(self.pk, status=self.Status.ACTIVE)
        self.status = self.Status.ACTIVE
        super().save(*args, **kwargs)
        if adding:
            self.history.create(action=CaseHistory.Action.CREATED, occurred_at=self.created_at, actor=actor_name(actor))

    @transaction.atomic
    def close(self, *, actor, reason, other_reason, comment):
        now = timezone.now()
        self.update_active(self.pk, status=self.Status.CLOSED, updated_at=now)
        if reason is not None:
            if reason.pk is None:
                reason.full_clean()
                reason.save()
            elif not ClosureReason.objects.filter(pk=reason.pk, name=reason.name, retired=False).exists():
                raise ValidationError("The selected reason changed. Choose a reason again.")
        elif not other_reason.strip():
            raise ValidationError("Enter a reason for closing this case.")
        self.refresh_from_db()
        self.history.create(
            action=CaseHistory.Action.CLOSED, occurred_at=now, actor=actor_name(actor),
            reason=reason, reason_text=reason.name if reason else other_reason.strip(),
            comment=comment, balance=self.balance,
        )

    @transaction.atomic
    def reopen(self, *, actor, closure_id, comment):
        now = timezone.now()
        changed = Case.objects.filter(pk=self.pk, status=self.Status.CLOSED).update(
            status=self.Status.ACTIVE, updated_at=now,
        )
        # A confirmation from a previous close/reopen cycle must not apply to a new closure.
        if not changed or self.history.first().pk != closure_id:
            raise CaseConflict("The case status has changed. Review the current case and try again.")
        self.history.create(action=CaseHistory.Action.REOPENED, occurred_at=now, actor=actor_name(actor), comment=comment)
        self.status = self.Status.ACTIVE
        self.updated_at = now

    @property
    def patient_name(self):
        return " ".join(filter(None, (
            self.patient_first_name, self.patient_middle_name, self.patient_last_name,
        )))

    @property
    def policyholder_name(self):
        if self.policyholder_is_patient:
            return self.patient_name
        return " ".join(filter(None, (
            self.policyholder_first_name, self.policyholder_middle_name, self.policyholder_last_name,
        )))

    @property
    def balance(self):
        return max(Decimal("0.00"), min(self.provider_charge, self.CHARGE_CAP) - self.amount_paid)

    def clean(self):
        super().clean()
        errors = {}
        if self.service_start and self.service_end and self.service_end < self.service_start:
            errors["service_end"] = "Enter an end date on or after the start date."
        if self.policyholder_is_patient:
            # The patient's name is authoritative, including after corrections.
            self.policyholder_first_name = self.policyholder_last_name = self.policyholder_middle_name = ""
        else:
            for field in ("policyholder_first_name", "policyholder_last_name"):
                if not getattr(self, field):
                    errors[field] = "Enter the policyholder’s name or select Same as patient."
        if errors:
            raise ValidationError(errors)


@receiver(pre_delete, sender=Case)
def keep_closed_case(sender, instance, **kwargs):
    # Also covers a stale admin bulk deletion confirmation.
    Case.update_active(instance.pk, status=Case.Status.ACTIVE)


class CaseHistory(models.Model):
    class Action(models.TextChoices):
        CREATED = "created", "Created"
        CLOSED = "closed", "Closed"
        REOPENED = "reopened", "Reopened"

    case = models.ForeignKey(Case, related_name="history", on_delete=models.CASCADE)
    action = models.CharField(max_length=8, choices=Action)
    occurred_at = models.DateTimeField(db_index=True)
    # Snapshot names so account and directory changes cannot rewrite past reports.
    actor = models.CharField(max_length=150, blank=True)
    reason = models.ForeignKey(ClosureReason, null=True, blank=True, related_name="closures", on_delete=models.PROTECT)
    reason_text = models.TextField(blank=True)
    comment = models.TextField(blank=True)
    balance = models.DecimalField("Balance at closure", max_digits=12, decimal_places=2, null=True, blank=True)

    class Meta:
        verbose_name_plural = "case history"
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["case"], condition=models.Q(action="created"), name="one_case_creation"),
            models.CheckConstraint(
                condition=(
                    models.Q(action="closed", balance__isnull=False, balance__gte=0) & ~models.Q(reason_text="")
                    | models.Q(action__in=["created", "reopened"], balance__isnull=True,
                               reason__isnull=True, reason_text="")
                ),
                name="valid_case_history",
            ),
        ]

    def __str__(self):
        return f"{self.case} — {self.get_action_display()}"


class DocumentKind(models.TextChoices):
    ASSIGNMENT = "assignment_of_benefits", "Assignment of benefits"
    CMS_1500 = "cms_1500", "CMS 1500"
    LEDGER = "ledger", "Ledger"
    EXPLANATION = "explanation_of_benefits", "Explanation of benefits"


def case_document_path(document, filename):
    # Unique paths avoid overwriting a previous upload while the DB transaction is open.
    suffix = Path(filename).suffix.lower()
    return f"{document.case.case_number}/{document.kind}-{uuid.uuid4().hex}{suffix}"


class CaseDocument(models.Model):
    case = models.ForeignKey(Case, related_name="documents", on_delete=models.CASCADE)
    kind = models.CharField("Document type", max_length=32, choices=DocumentKind)
    filename = models.CharField(max_length=255)
    content_type = models.CharField(max_length=128)
    size = models.PositiveIntegerField("Size in bytes")
    uploaded_at = models.DateTimeField(auto_now=True)
    file = models.FileField(
        storage=FileSystemStorage(file_permissions_mode=0o600, directory_permissions_mode=0o700),
        upload_to=case_document_path, max_length=200, editable=False,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["case", "kind"], name="unique_document_per_case_kind"),
            models.CheckConstraint(condition=models.Q(kind__in=DocumentKind.values), name="valid_case_document_kind"),
        ]

    def __str__(self):
        return f"{self.case} — {self.get_kind_display()}"

    @property
    def upload_revision(self):
        # Replacements keep the row ID but get a unique private storage path.
        return sha256(self.file.name.encode()).hexdigest()

    def delete_upload(self):
        """Delete the selected upload without saving any other case edits."""
        storage, name = self.file.storage, self.file.name
        with ExitStack() as rollback:
            with transaction.atomic(durable=True):
                row = CaseDocument.objects.filter(case_id=self.case_id, pk=self.pk)
                # Claim this exact upload before deleting it. Clearing the path
                # prevents post_delete from scheduling a second removal.
                if not row.filter(file=name, case__status=Case.Status.ACTIVE).update(file=""):
                    raise CaseDocument.DoesNotExist
                row.delete()
                try:
                    with storage.open(name, "rb") as source:
                        data = source.read()
                except FileNotFoundError:
                    pass  # Remove the broken database link, too.
                else:
                    storage.delete(name)
                    rollback.callback(storage.save, name, ContentFile(data))
            rollback.pop_all()

    delete_upload.alters_data = True

    def retire_file(self):
        if self.file:
            transaction.on_commit(partial(self.file.storage.delete, self.file.name), robust=True)


@receiver(post_delete, sender=CaseDocument)
def remove_deleted_document(sender, instance, **kwargs):
    # Includes deletions that cascade from a case in Django admin.
    instance.retire_file()


def template_path(version, filename):
    return f"document-templates/pre-suit-demand/{uuid.uuid4().hex}.docx"


def letter_path(letter, filename):
    return f"{letter.case.case_number}/letters/{uuid.uuid4().hex}.docx"


def letter_pdf_path(letter, filename):
    return Path(letter.file.name).with_suffix(".pdf").as_posix()


class DemandTemplate(models.Model):
    # The auto-incrementing primary key is the version number of this single master.
    filename = models.CharField(max_length=255)
    file = models.FileField(
        storage=FileSystemStorage(file_permissions_mode=0o600, directory_permissions_mode=0o700),
        upload_to=template_path, max_length=200, editable=False,
    )
    size = models.PositiveIntegerField("Size in bytes")
    sha256 = models.CharField(max_length=64, editable=False)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    activated_at = models.DateTimeField(null=True, editable=False)
    active = models.BooleanField(default=False, editable=False)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["active"], condition=models.Q(active=True),
                                    name="one_active_demand_template"),
        ]

    def __str__(self):
        return f"Pre-suit demand v{self.pk}"


class DemandLetter(models.Model):
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="demand_letters")
    template = models.ForeignKey(DemandTemplate, on_delete=models.PROTECT, related_name="letters")
    generated_at = models.DateTimeField(auto_now_add=True)
    filename = models.CharField(max_length=255, editable=False)
    file = models.FileField(
        storage=FileSystemStorage(file_permissions_mode=0o600, directory_permissions_mode=0o700),
        upload_to=letter_path, max_length=200, editable=False,
    )
    size = models.PositiveIntegerField("Size in bytes")
    sha256 = models.CharField(max_length=64, editable=False)
    pdf_file = models.FileField(
        storage=FileSystemStorage(file_permissions_mode=0o600, directory_permissions_mode=0o700),
        upload_to=letter_pdf_path, max_length=200, editable=False, blank=True,
    )
    pdf_size = models.PositiveIntegerField("PDF size in bytes", null=True, editable=False)
    pdf_sha256 = models.CharField("PDF checksum", max_length=64, blank=True, editable=False)

    class Meta:
        ordering = ["-pk"]

    def __str__(self):
        return f"{self.case} pre-suit demand #{self.pk}"

    @property
    def pdf_filename(self):
        return f"{self.filename.removesuffix('.docx')}.pdf"

    def save(self, *args, **kwargs):
        # Freeze the name with the document, even if the case is corrected later.
        if self._state.adding:
            self.filename = demand_letter_filename(self.case)
        super().save(*args, **kwargs)
