from contextlib import ExitStack
from pathlib import Path

from django import forms
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Window
from django.db.models.functions import Lower

from .document_types import CONTENT_TYPES, matches_format
from .models import (
    Case, CaseDocument, ClosureReason, DocumentKind, InsuranceCompany, InsuranceCompanyName,
    InsuranceCompanyPersonalContact, MedicalServiceProvider, MedicalServiceProviderContact,
)


class DocumentUploadField(forms.FileField):
    max_bytes = 10 * 1024 * 1024

    def __init__(self, label):
        super().__init__(
            label=label, required=False, max_length=255,
            widget=forms.FileInput(attrs={"accept": ",".join(CONTENT_TYPES)}),
        )

    def clean(self, data, initial=None):
        upload = super().clean(data, initial)
        if not upload:
            return None
        if upload.size > self.max_bytes:
            raise forms.ValidationError("Choose a file no larger than 10 MB.")
        name = upload.name.replace("\\", "/").split("/")[-1]
        if not name.isprintable():
            raise forms.ValidationError("Rename this file without special control characters.")
        extension = Path(name).suffix.lower()
        if extension not in CONTENT_TYPES or not matches_format(upload, extension):
            raise forms.ValidationError(
                "Choose a PDF, Word, single-file Pages, TXT, JPEG or PNG file with the matching extension."
            )
        upload.name = name
        upload.content_type = CONTENT_TYPES[extension]
        return upload


class CaseDocumentsForm(forms.Form):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for kind in DocumentKind:
            self.fields[kind.value] = DocumentUploadField(label=kind.label)

    def clean(self):
        super().clean()
        for key in self.files:
            if key not in self.fields:
                raise forms.ValidationError("Use one of the listed document fields.")
            if len(self.files.getlist(key)) > 1:
                self.add_error(key, "Choose one file for this document.")

    def save_case(self, case_form, *, actor, closure=None):
        # File storage doesn't participate in SQLite transactions. Roll back new
        # paths on failure and retire replaced paths only after a successful commit.
        with ExitStack() as cleanup:
            with transaction.atomic():
                case = case_form.save(commit=False)
                case.save(
                    actor=actor, mailing_revision=case_form.data.get("mailing_revision", ""),
                    confirm_shared=case_form.data.get("confirm_shared") == "yes",
                )
                for kind, upload in self.cleaned_data.items():
                    if not upload:
                        continue
                    document = case.documents.filter(kind=kind).first() or CaseDocument(case=case, kind=kind)
                    document.store_upload(upload, cleanup)
                if closure:
                    case.close(actor=actor, **closure.cleaned_data)
            cleanup.pop_all()
        return case


def directory_records(model, name_field):
    return model.objects.annotate(
        same_name_count=Window(Count("pk"), partition_by=Lower(name_field)),
    ).order_by(Lower(name_field), "address", "pk")


def directory_label(record):
    label = str(record)
    if record.same_name_count > 1:
        label += f" — {record.address} (#{record.pk})"
    return label if record.is_active else f"{label} (inactive)"


class ProviderSelect(forms.Select):
    def create_option(self, name, value, *args, **kwargs):
        option = super().create_option(name, value, *args, **kwargs)
        if value:
            # Duplicate offices include an address in the option label, never in a case name.
            option["attrs"]["data-short-name"] = value.instance.short_name
        return option


class CaseForm(forms.ModelForm):
    class Meta:
        model = Case
        fields = [
            "provider", "insurance_company", "claim_number", "date_of_loss",
            "patient_first_name", "patient_last_name", "patient_middle_name",
            "policyholder_is_patient", "policyholder_first_name", "policyholder_last_name",
            "policyholder_middle_name", "service_start", "service_end", "provider_charge",
            "amount_paid", "comments", "psd_sent_date",
        ]
        widgets = {
            field: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
            for field in ("date_of_loss", "service_start", "service_end", "psd_sent_date")
        }
        widgets["provider"] = ProviderSelect()
        widgets["comments"] = forms.Textarea(attrs={"rows": 5})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.fields:  # View-only admin forms have no editable fields.
            return
        self.sent_date_blocker = ""
        if "psd_sent_date" in self.fields:
            if self.instance.preparing_resend:
                self.fields["psd_sent_date"].label = "Replacement PSD sent date"
                self.initial["psd_sent_date"] = None
            if not self.instance.psd_sent_date or self.instance.preparing_resend:
                self.sent_date_blocker = self.instance.sent_blocker()
        if self.instance._state.adding:
            self.fields["service_start"].widget.attrs["data-new-case"] = True
        provider = self.fields["provider"]
        # Retain each current selection on edits, including a mailed case's locked insurer.
        provider.queryset = directory_records(MedicalServiceProvider, "short_name").filter(
            Q(is_active=True) | Q(pk=self.instance.provider_id)
        )
        provider.label_from_instance = directory_label
        provider.empty_label = "Select a provider"
        insurer = self.fields["insurance_company"]
        insurer.queryset = directory_records(InsuranceCompany, "short_name").filter(
            Q(is_active=True) | Q(pk=self.instance.insurance_company_id),
            pk__in=InsuranceCompanyName.objects.values("company_id"),
        )
        insurer.label_from_instance = directory_label
        insurer.empty_label = "Select an insurance company"
        if self.instance.mailing_id:
            insurer.disabled = True
            insurer.help_text = "The insurer is fixed while a certified mail number is assigned."
            if "psd_sent_date" in self.fields and self.instance.psd_sent_date and not self.instance.preparing_resend:
                self.fields["psd_sent_date"].required = True
        for field in ("provider_charge", "amount_paid"):
            self.fields[field].widget.attrs.update(min="0", inputmode="decimal")

    def clean_psd_sent_date(self):
        value = self.cleaned_data["psd_sent_date"]
        if value and self.sent_date_blocker:
            raise forms.ValidationError(self.sent_date_blocker)
        if self.instance.preparing_resend:
            if not value:
                return self.instance.psd_sent_date
            self.instance._send_replacement = True
        if self.instance.mailing_id and (self.instance.preparing_resend or value != self.instance.psd_sent_date):
            members = self.instance.mailing.date_members
            if any(c.is_closed for c in members):
                raise forms.ValidationError("Reopen all cases in this envelope before changing the sent date.")
            if len(members) > 1 and self.data.get("confirm_shared") != "yes":
                raise forms.ValidationError("Confirm the sent date for all cases in this envelope.")
        return value


class ClosureReasonForm(forms.ModelForm):
    class Meta:
        model = ClosureReason
        fields = ["name"]


class CloseCaseForm(forms.Form):
    return_label = forms.BooleanField(required=False)
    label_decision = forms.ChoiceField(
        required=False, choices=[("pending", "Decide later"), ("available", "Yes"), ("unavailable", "No")],
    )
    reason = forms.ChoiceField(
        label="Reason for closing", widget=forms.RadioSelect,
        error_messages={"required": "Choose a reason for closing.", "invalid_choice": "Choose an available reason."},
    )
    other_reason = forms.CharField(label="Explain why you’re closing this case", required=False,
                                   widget=forms.Textarea(attrs={"rows": 2}))
    new_reason = forms.CharField(label="New reason", required=False, max_length=150)
    comment = forms.CharField(label="Additional comments", required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reasons = {str(r.pk): r for r in ClosureReason.objects.filter(retired=False)}
        self.fields["reason"].choices = [
            *((key, reason.name) for key, reason in self.reasons.items()),
            ("other", "Other"), ("new", "Add new reason"),
        ]

    def clean(self):
        values = super().clean()
        choice = values.get("reason")
        name = values.pop("new_reason", "")
        if choice == "new":
            form = ClosureReasonForm({"name": name})
            if not form.is_valid():
                for errors in form.errors.values():
                    self.add_error("new_reason", errors)
            else:
                values["reason"] = form.instance
        elif choice == "other":
            values["reason"] = None
            if not values.get("other_reason"):
                self.add_error("other_reason", "Enter a reason for this case.")
        elif choice:
            values["reason"] = self.reasons[choice]
        return values


class ReopenCaseForm(forms.Form):
    closure_id = forms.IntegerField(min_value=1, widget=forms.HiddenInput)
    comment = forms.CharField(label="Reopening comment", required=False, widget=forms.Textarea(attrs={"rows": 3}))


class ProviderForm(forms.ModelForm):
    class Meta:
        model = MedicalServiceProvider
        fields = ["name", "short_name", "address", "tax_id"]
        help_texts = {
            "name": "Used in letters and other communications.",
            "short_name": "Used in lists, cases and new letter filenames.",
        }
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "tax_id": forms.TextInput(attrs={"autocomplete": "off"}),
        }

    def __init__(self, *args, show_tax_id=False, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            field = self.fields["tax_id"]
            field.required = False
            if not show_tax_id:
                self.initial["tax_id"] = ""
                field.widget.attrs["placeholder"] = self.instance.masked_tax_id
                field.help_text = "Leave blank to keep the current ID or enter a new nine-digit ID."

    def clean_tax_id(self):
        return self.cleaned_data["tax_id"] or self.instance.tax_id


class InsuranceCompanyForm(forms.ModelForm):
    class Meta:
        model = InsuranceCompany
        fields = ["short_name", "address", "contact_name", "phone"]
        labels = {"contact_name": "Name", "phone": "Phone number"}
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "phone": forms.TextInput(attrs={"type": "tel"}),
        }


class BaseCompanyNameFormSet(forms.BaseInlineFormSet):
    default_error_messages = {"too_few_forms": "Enter at least one official company name."}

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        # A stale or altered list of IDs must never leave a company nameless
        # or allow a name from another company to count towards the minimum.
        existing = dict(self.get_queryset().values_list("pk", "name"))
        posted = [form.instance.pk for form in self.initial_forms]
        if len(posted) != len(existing) or set(posted) != set(existing):
            raise forms.ValidationError("The list of names has changed. Reload the page and try again.")

        original = {name.casefold(): pk for pk, name in existing.items()}
        seen = set()
        for form in self.forms:
            data = form.cleaned_data
            if not data or data.get("DELETE"):
                continue
            key = data["name"].casefold()
            if key in seen:
                form.add_error("name", "Enter each official company name only once.")
            elif key in original and original[key] != form.instance.pk:
                form.add_error("name", "This name already has its own row. Keep it there.")
            seen.add(key)


CompanyNameFormSet = forms.inlineformset_factory(
    InsuranceCompany, InsuranceCompanyName, formset=BaseCompanyNameFormSet,
    fields=["name"],
    min_num=1, validate_min=True, extra=0,
)


class BaseContactFormSet(forms.BaseInlineFormSet):
    def __init__(self, *args, page_number=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Page through saved people to keep each edit request small.
        self.page = Paginator(self.queryset.order_by("pk"), 25).get_page(page_number)
        self.queryset = self.page.object_list
        # There are no spare rows. Every added person needs a name.
        self.form_kwargs["empty_permitted"] = False

    def clean(self):
        super().clean()
        if any(self.errors):
            return

        # Check the parent and page for every ID, including rows marked for removal.
        existing = set(self.get_queryset().values_list("pk", flat=True))
        submitted = [form.instance.pk for form in self.initial_forms]
        if (len(submitted) != len(existing) or set(submitted) != existing
                or any(form.cleaned_data.get("id") for form in self.extra_forms)):
            raise forms.ValidationError("The list of contacts has changed. Reload the page and try again.")


def contact_formset(parent, contact):
    return forms.inlineformset_factory(
        parent, contact, formset=BaseContactFormSet, fields=["name", "phone", "email", "position"],
        widgets={"phone": forms.TextInput(attrs={"type": "tel"})}, extra=0,
    )


PersonalContactFormSet = contact_formset(InsuranceCompany, InsuranceCompanyPersonalContact)
ProviderContactFormSet = contact_formset(MedicalServiceProvider, MedicalServiceProviderContact)
