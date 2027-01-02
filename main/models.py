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
from django.db.models.functions import Cast, Coalesce, Length, Lower, Round, Trim
from django.db.models.lookups import GreaterThan
from django.db.models.signals import post_delete, pre_delete
from django.dispatch import receiver
from django.utils import timezone
from django.utils.formats import date_format

from .letter_filenames import demand_letter_filename, loss_stamp


def normalize_tax_id(value):
    value = str(value).strip()
    if not re.fullmatch(r"[0-9]{2}-?[0-9]{7}|[0-9]{3}-[0-9]{2}-[0-9]{4}", value):
        raise ValidationError({"tax_id": "Enter a nine-digit tax ID with or without hyphens."})
    return value.replace("-", "")


class MedicalServiceProvider(models.Model):
    is_active = models.BooleanField("Active", default=True, editable=False)
    name = models.CharField("Official name", max_length=200)
    short_name = models.CharField(max_length=200)
    address = models.TextField(max_length=500)
    tax_id = models.CharField(
        "Tax ID", max_length=11, help_text="Nine digits, with or without hyphens."
    )
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)

    class Meta:
        ordering = [Lower("short_name"), "pk"]
        constraints = [
            models.CheckConstraint(
                condition=GreaterThan(Length(Trim("short_name")), 0), name="provider_has_short_name",
            ),
            models.UniqueConstraint(
                fields=["name", "address", "tax_id"],
                name="unique_provider_office",
                violation_error_message="A provider with this name, address and tax ID already exists.",
            )
        ]

    def __str__(self):
        return self.short_name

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
    is_active = models.BooleanField("Active", default=True, editable=False)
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
    is_active = models.BooleanField("Active", default=True, editable=False)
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


class CertifiedMail(models.Model):
    """One physical label, in entry order. Linked cases make up the envelope."""

    number = models.CharField("Tracking number", max_length=22, unique=True)
    assigned_on = models.DateField(null=True, editable=False)
    lost_on = models.DateField(null=True, editable=False)
    sent_on = models.DateField(null=True, editable=False)
    disposition = models.CharField(
        max_length=12, blank=True, editable=False,
        choices=[("pending", "Pending review"), ("unavailable", "Unavailable")],
    )

    class Meta:
        verbose_name = "certified mail label"
        ordering = ["pk"]
        constraints = [
            # SQLite's built-in GLOB works during offline backup integrity checks.
            models.CheckConstraint(
                condition=models.Func(models.Value("[0-9]" * 22), models.F("number"),
                                      function="GLOB", output_field=models.BooleanField()),
                name="certified_mail_22_digits",
            ),
        ]

    def __str__(self):
        return " ".join(self.number[i:i + 4] for i in range(0, len(self.number), 4))

    @property
    def members(self):
        return list(self.cases.all())

    @property
    def sent_date(self):
        return self.sent_on or next(
            (c.psd_sent_date for c in self.members if c.psd_sent_date and not c.preparing_resend), None
        )

    @property
    def status(self):
        if self.sent_on:
            return "Sent"
        if self.disposition:
            return self.get_disposition_display()
        if not self.members:
            return "Lost" if self.lost_on else "Available"
        return "Sent" if self.sent_date else "Assigned"

    @property
    def date_members(self):
        # A sent envelope may have members whose current label has since changed.
        # They must still be listed when correcting this envelope's date.
        members = self.members
        if not self.sent_on:
            return members
        if not hasattr(self, "_former_members"):
            from .lifecycle import with_stages

            self._former_members = list(with_stages(Case.objects.filter(
                deliveries__mailing=self,
            ).exclude(mailing=self).select_related("provider")))
        return [*members, *self._former_members]

    def matching_letter_ids(self, members):
        models.prefetch_related_objects(members, "demand_letters")
        tracking = str(self)
        return {
            case.pk: [
                letter.pk for letter in case.demand_letters.all()
                if letter.tracking_number == tracking and letter.file and not letter.canceled_at
            ]
            for case in members
        }

    @property
    def revision(self):
        # Bind pending mail to its actual copies, even when two are saved on the same day.
        members = self.date_members
        letters = {} if self.sent_on else self.matching_letter_ids(members)
        return str(self.pk) + "".join(
            f"/{case.pk}-{case.status}-{case.psd_sent_date}-{case.updated_at if case.preparing_resend else ''}"
            f"-{letters.get(case.pk, [])}"
            for case in members
        )

    def can_share_with(self, insurer_id):
        return not (self.lost_on or self.sent_date or self.disposition) and bool(self.members) and all(
            c.status == Case.Status.ACTIVE and c.insurance_company_id == insurer_id
            for c in self.members
        )


def actor_name(user):
    return user.get_username() if user and user.is_authenticated else ""


class CaseQuerySet(models.QuerySet):
    def with_benefits(self):
        # Sum integer cents so SQLite rounding and unrelated joins cannot affect the credit.
        paid = PaymentAllocation.objects.filter(
            case_id=models.OuterRef("pk"), revision__current=True, revision__void_reason="",
        ).values("case_id").annotate(
            cents=models.Sum(Cast(Round(models.F("benefits") * 100), models.BigIntegerField())),
        )
        return self.annotate(credited_cents=Coalesce(models.Subquery(paid.values("cents")), 0))

    def with_envelopes(self):
        # Include every member, even if the list filters hide some cases.
        from .lifecycle import with_stages

        letters = DemandLetter.objects.filter(
            case_id=models.OuterRef("pk"), canceled_at__isnull=True,
        ).exclude(file="").order_by(
            "-generated_at", "-pk",
        )
        members = with_stages(Case.objects.select_related("provider")).annotate(
            saved_letter_id=models.Subquery(letters.values("pk")[:1]),
            saved_tracking=models.Subquery(letters.values("tracking_number")[:1]),
            saved_at=models.Subquery(letters.values("generated_at")[:1]),
        )
        return self.select_related("mailing").prefetch_related(models.Prefetch("mailing__cases", queryset=members))


class Case(models.Model):
    objects = CaseQuerySet.as_manager()

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        CLOSED = "closed", "Closed"

    class Recommendation(models.TextChoices):
        SUIT = "suit", "Potential suit"
        CLOSURE = "closure", "Potential closure"
        RESEND = "resend", "Resend PSD"

    recommendation = models.CharField(max_length=8, choices=Recommendation, blank=True, editable=False)
    recommended_at = models.DateTimeField(null=True, editable=False)
    preparing_resend = models.BooleanField(default=False, editable=False)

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
    original_balance = models.DecimalField(max_digits=12, decimal_places=2, editable=False)
    comments = models.TextField(blank=True)
    previous_tracking_number = models.CharField(max_length=100, blank=True, editable=False)
    mailing = models.ForeignKey(
        CertifiedMail, related_name="cases", on_delete=models.PROTECT, null=True, editable=False,
    )
    psd_generated_date = models.DateField(
        "Pre-suit demand generated date", null=True, blank=True, editable=False,
    )
    psd_sent_date = models.DateField("Pre-suit demand sent date", null=True, blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(recommendation="", recommended_at__isnull=True) |
                models.Q(status="active", recommendation__in=["suit", "closure", "resend"], recommended_at__isnull=False),
                name="valid_recommendation",
            ),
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
        # Keep patient information out of Django logs and protected-delete messages.
        return self.case_number if self.pk else "New case"

    @property
    def case_name(self):
        return f"{self.provider.short_name} - {self.patient_last_name} - {loss_stamp(self.date_of_loss)}"

    @property
    def is_closed(self):
        return self.status == self.Status.CLOSED

    @property
    def stage_label(self):
        from .lifecycle import Stage

        return Stage(self.stage).label if self.stage else "—"

    @property
    def days_waiting(self):
        from .certified_mail import EASTERN

        if self.psd_sent_date:
            return max(0, (timezone.localdate(timezone=EASTERN) - self.psd_sent_date).days)
        return None

    @property
    def tracking_number(self):
        return str(self.mailing) if self.mailing else ""

    @property
    def generation_revision(self):
        # A returned number can be assigned to the same case again.
        return f"{self.pk}/{self.mailing_id}/{self.preparing_resend}/{self.updated_at.isoformat()}"

    def response_blocks_letter(self, letter):
        # Only the pending replacement is blocked. Prior mailings can be reprinted.
        return self.preparing_resend and self.response_at and letter.tracking_number == self.tracking_number

    def sent_blocker(self, *, printing=False):
        response_case, reason = self._mailing_issue()
        if response_case or (printing and reason):
            case = response_case or self
            return f"{case.patient_name} ({case.case_number}) — {reason}"
        return reason

    def _mailing_issue(self):
        """Return the case with the PSD response, if any, and a name-free reason."""
        if self.is_closed:
            return None, "This case is closed."
        if self.psd_sent_date and not self.preparing_resend:
            return None, "The PSD is already marked as sent."
        if not self.mailing_id:
            return None, "Assign a certified mail tracking number first."
        for member in self.mailing.members:
            if member.is_closed or (member.psd_sent_date and not member.preparing_resend):
                return None, "Every case in the envelope must be active and unsent."
            if member.preparing_resend:
                if not hasattr(member, "response_at"):
                    return Case.objects.with_envelopes().get(pk=self.pk)._mailing_issue()
                if member.response_at:
                    return member, "A PSD response blocks this resend. Review the recommendation."
                if member.recommendation != self.Recommendation.RESEND:
                    return None, "The resend recommendation changed. Review the case."
                if (not member.saved_letter_id or member.saved_tracking != self.tracking_number
                        or member.saved_at < member.recommended_at):
                    return None, "Generate a new PSD for the replacement tracking number first."
            if not member.has_saved_letter():
                if member.pk == self.pk:
                    return None, "Save a pre-suit demand letter first."
                return None, "Another case in this envelope needs a saved letter."
        return None, ""

    def has_saved_letter(self):
        # with_envelopes() preloads the latest saved letter for each member.
        if hasattr(self, "saved_letter_id"):
            return self.saved_letter_id is not None
        return self.demand_letters.filter(canceled_at__isnull=True).exclude(file="").exists()

    @classmethod
    def update_active(cls, pk, **changes):
        # Take the SQLite writer slot and check the status in the same statement.
        # A page opened before closure cannot overwrite it with a stale instance.
        if not cls.objects.filter(pk=pk, status=cls.Status.ACTIVE).update(**changes):
            if not cls.objects.filter(pk=pk).exists():
                raise cls.DoesNotExist
            raise CaseConflict("This case is closed. Reopen it before making changes.")

    @transaction.atomic
    def save(self, *args, actor=None, mailing_revision=None, confirm_shared=False, **kwargs):
        adding = self._state.adding
        if adding:
            if self.mailing_id:
                raise CaseConflict("Assign a tracking number after saving the case.")
            # Direct creates can bypass ModelForm validation and supply ISO strings.
            for field in ("date_of_loss", "service_start", "service_end"):
                setattr(self, field, self._meta.get_field(field).to_python(getattr(self, field)))
            self.clean()
            self.original_balance = self.balance_before_payments
        else:
            if self.is_closed:
                raise CaseConflict("Reopen this case before making changes.")
            self.update_active(self.pk, status=self.Status.ACTIVE)
            self._check_mailing(mailing_revision, confirm_shared, kwargs.get("update_fields"), actor)
        self.status = self.Status.ACTIVE
        super().save(*args, **kwargs)
        if adding:
            self.history.create(action=CaseHistory.Action.CREATED, occurred_at=self.created_at, actor=actor_name(actor))

    def _check_mailing(self, revision, confirm_shared, update_fields, actor):
        # Read again after acquiring the writer slot, including for admin edits.
        current = Case.objects.with_envelopes().get(pk=self.pk)
        # Ordinary case edits cannot replace a recommendation made in another tab.
        self.recommendation = current.recommendation
        self.recommended_at = current.recommended_at
        self.preparing_resend = current.preparing_resend
        if self.mailing_id != current.mailing_id or (revision and not self.mailing_id):
            raise CaseConflict("The tracking number changed. Review the case and try again.")
        if self.psd_sent_date:
            self.psd_sent_date = self._meta.get_field("psd_sent_date").to_python(self.psd_sent_date)
        replacement = current.preparing_resend and getattr(self, "_send_replacement", False)
        changing_date = (replacement or self.psd_sent_date != current.psd_sent_date) and (
            update_fields is None or "psd_sent_date" in update_fields
        )
        if changing_date and (not current.psd_sent_date or current.preparing_resend):
            # The editor can redirect with this message. Keep names out of cookies.
            _, reason = current._mailing_issue()
            if reason:
                raise CaseConflict(reason)
        if not self.mailing_id:
            if changing_date:
                if not self.psd_sent_date:
                    raise CaseConflict("Preserve the original PSD sent date.")
                self.deliveries.update_or_create(
                    mailing=None, defaults={"sent_date": self.psd_sent_date, "tracking_number": self.previous_tracking_number},
                )
                if current.psd_sent_date:
                    # A legacy manual tracking number has no CertifiedMail envelope.
                    from .lifecycle import with_stages

                    previous = with_stages(Case.objects.all()).get(pk=self.pk)
                    self.history.create(
                        action=CaseHistory.Action.SENT, occurred_at=timezone.now(), actor=actor_name(actor),
                        previous_stage=previous.stage_label,
                        comment=CaseHistory.date_correction_comment(
                            current.psd_sent_date, self.psd_sent_date, current.previous_tracking_number,
                        ),
                    )
            return
        if current.insurance_company_id != self.insurance_company_id:
            raise CaseConflict("The insurer cannot change while a tracking number is assigned.")
        mailing = current.mailing
        if revision is not None and revision != mailing.revision:
            raise CaseConflict("The envelope changed. Review the case and try again.")
        if not changing_date:
            return
        if not self.psd_sent_date:
            raise CaseConflict("A sent tracking number cannot be returned to inventory.")
        if any(c.is_closed for c in mailing.date_members):
            raise CaseConflict("Reopen all cases in the envelope before changing the sent date.")
        if len(mailing.date_members) > 1:
            if not confirm_shared or revision != mailing.revision:
                raise CaseConflict("Confirm the sent date for all cases in the envelope.")
        from .case_sending import record_sending

        record_sending(
            mailing, self.psd_sent_date, actor, correction=bool(current.psd_sent_date and not current.preparing_resend),
        )
        if current.preparing_resend:
            self.recommendation, self.recommended_at, self.preparing_resend = "", None, False
            self._send_replacement = False

    @transaction.atomic
    def close(self, *, actor, reason, other_reason, comment, return_label=False, label_decision=""):
        now = timezone.now()
        from .lifecycle import Stage, with_stages

        self.update_active(self.pk, status=self.Status.ACTIVE)
        previous = with_stages(Case.objects.all()).get(pk=self.pk)
        if previous.preparing_resend:
            from .certified_mail import cancel_resend

            cancel_resend(previous, label_decision or "pending", actor)
        self.update_active(self.pk, status=self.Status.CLOSED, updated_at=now, recommendation="", recommended_at=None)
        if reason is not None:
            if reason.pk is None:
                reason.full_clean()
                reason.save()
            elif not ClosureReason.objects.filter(pk=reason.pk, name=reason.name, retired=False).exists():
                raise ValidationError("The selected reason changed. Choose a reason again.")
        elif not other_reason.strip():
            raise ValidationError("Enter a reason for closing this case.")
        self.refresh_from_db()
        if self.mailing_id and not self.psd_sent_date:
            shared = self.mailing.cases.exclude(pk=self.pk).exists()
            if shared and return_label:
                raise CaseConflict("A shared label must stay with the other cases.")
            if shared or return_label or label_decision:
                self._remove_from_mailing(label_decision or "available")
        elif return_label:
            raise CaseConflict("Only an unused label can be returned.")
        self.history.create(
            action=CaseHistory.Action.CLOSED, occurred_at=now, actor=actor_name(actor),
            reason=reason, reason_text=reason.name if reason else other_reason.strip(),
            comment=comment, balance=self.balance, previous_stage=Stage(previous.stage).label,
        )

    def _remove_from_mailing(self, decision="available"):
        # Called inside the locked unassign or close operation.
        mailing = self.mailing
        Case.objects.filter(pk=self.pk).update(mailing=None, updated_at=timezone.now())
        self.mailing = None
        if not Case.objects.filter(mailing=mailing).exists():
            mailing.assigned_on = None
            if decision not in ("available", "pending", "unavailable"):
                raise CaseConflict("Choose whether the tracking number can be reused.")
            mailing.disposition = "" if decision == "available" else decision
            mailing.save(update_fields=["assigned_on", "disposition"])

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
    def balance_before_payments(self):
        return max(Decimal("0.00"), min(Decimal(self.provider_charge), self.CHARGE_CAP) - Decimal(self.amount_paid))

    @property
    def benefits_received(self):
        if not self.pk:
            return Decimal("0.00")
        if hasattr(self, "credited_cents"):
            return Decimal(self.credited_cents) / 100
        return sum(self.allocations.filter(revision__current=True, revision__void_reason="").values_list(
            "benefits", flat=True,
        ), Decimal("0.00"))

    @property
    def balance(self):
        return max(Decimal("0.00"), self.balance_before_payments - self.benefits_received)

    @property
    def overpayment(self):
        return max(Decimal("0.00"), self.benefits_received - self.balance_before_payments)

    @property
    def total_benefits_paid(self):
        return Decimal(self.amount_paid) + self.benefits_received

    def clean(self):
        super().clean()
        errors = {}
        if self._state.adding:
            if self.date_of_loss and self.service_start and self.service_start < self.date_of_loss:
                errors["service_start"] = "Enter a service start date on or after the date of loss."
            if self.psd_sent_date:
                errors["psd_sent_date"] = "Save a pre-suit demand letter before entering a sent date."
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
    if Case.objects.filter(pk=instance.pk, mailing__isnull=False).exists():
        raise CaseConflict("Cases linked to certified mail cannot be deleted.")


class CaseHistory(models.Model):
    DATE_CORRECTION_PREFIX = "Sent date corrected · "

    class Action(models.TextChoices):
        CREATED = "created", "Created"
        CLOSED = "closed", "Closed"
        REOPENED = "reopened", "Reopened"
        RECOMMEND = "recommend", "Recommendation changed"
        RESPONSE = "response", "PSD response corrected"
        SENT = "sent", "PSD sent"
        CANCEL = "cancel", "Resend canceled"

    case = models.ForeignKey(Case, related_name="history", on_delete=models.CASCADE)
    action = models.CharField(max_length=12, choices=Action)
    previous_stage = models.CharField(max_length=40, blank=True)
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
                    | models.Q(action__in=["created", "reopened", "recommend", "response", "sent", "cancel"], balance__isnull=True,
                               reason__isnull=True, reason_text="")
                ),
                name="valid_case_history",
            ),
        ]

    @classmethod
    def date_correction_comment(cls, previous, corrected, tracking):
        dates = f"{date_format(previous, 'M j, Y')} → {date_format(corrected, 'M j, Y')}"
        return cls.DATE_CORRECTION_PREFIX + dates + (f"\nTracking number {tracking}" if tracking else "")

    @property
    def date_correction(self):
        # Older system-generated corrections contain only the corrected date and tracking.
        if self.action == self.Action.SENT and self.comment.startswith(self.DATE_CORRECTION_PREFIX):
            return self.comment.removeprefix(self.DATE_CORRECTION_PREFIX)
        return ""

    def __str__(self):
        return f"{self.case} — {self.get_action_display()}"


class Correspondence(models.Model):
    class Sender(models.TextChoices):
        INSURER = "insurer", "Insurance company"
        PROVIDER = "provider", "Medical service provider"
        OTHER = "other", "Other"

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        MAIL = "mail", "Mail"

    case = models.ForeignKey(Case, related_name="correspondence", on_delete=models.CASCADE)
    received_at = models.DateTimeField("Date received", auto_now_add=True)
    correspondence_date = models.DateField(null=True, blank=True)
    actor = models.CharField(max_length=150, blank=True)
    sender = models.CharField(max_length=12, choices=Sender)
    # Keep the sender as logged even if a directory entry or case assignment changes.
    sender_name = models.CharField(max_length=200)
    channel = models.CharField("Received via", max_length=8, choices=Channel)
    payment_included = models.BooleanField()
    psd_response = models.BooleanField("PSD response", default=False)
    notes = models.TextField(blank=True)
    document_description = models.TextField(blank=True)

    class Meta:
        verbose_name_plural = "correspondence"
        ordering = ["-received_at", "-pk"]

    def __str__(self):
        return f"{self.case} — Correspondence #{self.pk}"

    @property
    def reply_label(self):
        if self.sender == self.Sender.OTHER:
            return f"Correspondence from {self.sender_name}"
        return f"Correspondence from {self.get_sender_display()} · {self.sender_name}"

    @classmethod
    def for_case(cls, case_id):
        shared = PaymentAllocation.objects.filter(case_id=case_id, revision__current=True)
        return cls.objects.filter(
            models.Q(case_id=case_id) | models.Q(pk__in=shared.values("revision__entry_id"))
        )

    def check_open(self):
        if self.case.is_closed or self.payments.filter(current=True, allocations__case__status=Case.Status.CLOSED).exists():
            raise CaseConflict("Reopen the closed cases linked to this correspondence before making changes.")


class PaymentRevision(models.Model):
    """One version per save. Earlier distributions stay available for review."""
    class Method(models.TextChoices):
        CHECK = "check", "Check"
        ELECTRONIC = "electronic", "Electronic transfer"
        OTHER = "other", "Other"

    entry = models.ForeignKey(Correspondence, related_name="payments", on_delete=models.PROTECT)
    current = models.BooleanField(default=True)
    method = models.CharField(max_length=16, choices=Method, blank=True)
    reference = models.TextField(blank=True)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    recorded_at = models.DateTimeField(auto_now_add=True)
    actor = models.CharField(max_length=150, blank=True)
    void_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["entry"], condition=models.Q(current=True), name="one_current_payment"),
            models.CheckConstraint(condition=models.Q(total__gt=0), name="positive_payment"),
        ]

    def __str__(self):
        return f"Payment #{self.entry_id} · revision {self.pk}"


class PaymentAllocation(models.Model):
    revision = models.ForeignKey(PaymentRevision, related_name="allocations", on_delete=models.PROTECT)
    case = models.ForeignKey(Case, related_name="allocations", on_delete=models.PROTECT)
    benefits = models.DecimalField(max_digits=12, decimal_places=2)
    interest = models.DecimalField(max_digits=12, decimal_places=2)
    penalty = models.DecimalField(max_digits=12, decimal_places=2)
    postage = models.DecimalField(max_digits=12, decimal_places=2)
    psd_response = models.BooleanField("PSD response")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["revision", "case"], name="one_allocation_per_case"),
            models.CheckConstraint(
                condition=models.Q(benefits__gte=0, interest__gte=0, penalty__gte=0, postage__gte=0) & (
                    models.Q(benefits__gt=0) | models.Q(interest__gt=0) | models.Q(penalty__gt=0) | models.Q(postage__gt=0)
                ), name="positive_allocation",
            ),
        ]

    def __str__(self):
        return f"{self.case} · ${self.total:,.2f}"

    @property
    def total(self):
        return self.benefits + self.interest + self.penalty + self.postage


class DocumentKind(models.TextChoices):
    """The fixed, replaceable slots on the case form."""
    ASSIGNMENT = "assignment_of_benefits", "Assignment of benefits"
    CMS_1500 = "cms_1500", "CMS 1500"
    LEDGER = "ledger", "Ledger"
    EXPLANATION = "explanation_of_benefits", "Explanation of benefits"
    BUNDLED = "bundled_documents", "Bundled documents"


def case_document_path(document, filename):
    # Unique paths avoid overwriting a previous upload while the DB transaction is open.
    suffix = Path(filename).suffix.lower()
    return f"{document.case.case_number}/{document.kind}-{uuid.uuid4().hex}{suffix}"


REPLY = "correspondence"


class CaseDocument(models.Model):
    case = models.ForeignKey(Case, related_name="documents", on_delete=models.CASCADE)
    kind = models.CharField("Document type", max_length=32, choices=[*DocumentKind.choices, (REPLY, "Correspondence")])
    correspondence = models.ForeignKey(
        Correspondence, related_name="attachments", on_delete=models.CASCADE, null=True, editable=False,
    )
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
            models.UniqueConstraint(
                fields=["case", "kind"], condition=models.Q(correspondence__isnull=True),
                name="unique_document_per_case_kind",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(kind__in=DocumentKind.values, correspondence__isnull=True)
                    | models.Q(kind=REPLY, correspondence__isnull=False)
                ),
                name="valid_case_document_kind",
            ),
        ]

    def __str__(self):
        return f"{self.case} — {self.get_kind_display()}"

    def save(self, *args, **kwargs):
        if self.correspondence_id and self.correspondence.case_id != self.case_id:
            raise ValidationError("The attachment and correspondence must belong to the same case.")
        super().save(*args, **kwargs)

    def store_upload(self, upload, cleanup):
        self.retire_file()
        self.filename = upload.name
        self.content_type = upload.content_type
        self.size = upload.size
        self.file.save(upload.name, upload, save=False)
        cleanup.callback(self.file.storage.delete, self.file.name)
        self.save()

    @property
    def upload_revision(self):
        # Replacements keep the row ID but get a unique private storage path.
        return sha256(self.file.name.encode()).hexdigest()

    def delete_upload(self, *, viewing_case_id=None):
        """Delete the selected upload without saving any other case edits."""
        storage, name = self.file.storage, self.file.name
        with ExitStack() as rollback:
            with transaction.atomic(durable=True):
                row = CaseDocument.objects.filter(case_id=self.case_id, pk=self.pk)
                # Claim this exact upload before deleting it. Clearing the path
                # prevents post_delete from scheduling a second removal.
                if not row.filter(file=name, case__status=Case.Status.ACTIVE).update(file=""):
                    raise CaseDocument.DoesNotExist
                if self.correspondence_id:
                    entry = Correspondence.for_case(viewing_case_id or self.case_id).get(pk=self.correspondence_id)
                    entry.check_open()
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
    tracking_number = models.CharField(max_length=27, null=True, editable=False)
    canceled_at = models.DateTimeField(null=True, editable=False)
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
            self.tracking_number = self.case.tracking_number
        super().save(*args, **kwargs)


class MailingRecord(models.Model):
    """One case's participation in a sent envelope, independent of its next mailing."""
    case = models.ForeignKey(Case, on_delete=models.PROTECT, related_name="deliveries")
    mailing = models.ForeignKey(CertifiedMail, on_delete=models.PROTECT, related_name="deliveries", null=True)
    tracking_number = models.CharField(max_length=100, blank=True)
    sent_date = models.DateField()
    # Existing direct letter deletion retains the tracking and sent-date record.
    letter = models.ForeignKey(DemandLetter, on_delete=models.SET_NULL, null=True, related_name="deliveries")

    class Meta:
        ordering = ["-pk"]
        constraints = [
            models.UniqueConstraint(fields=["case", "mailing"], name="one_delivery_per_case_and_label"),
        ]

    def __str__(self):
        return f"{self.case} · {self.sent_date}"
