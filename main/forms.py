from django import forms
from django.db import transaction
from django.db.models import Count, F, Window
from django.db.models.functions import Lower

from .models import Case, InsuranceCompany, InsuranceCompanyName, MedicalServiceProvider


class CaseForm(forms.ModelForm):
    class Meta:
        model = Case
        fields = [
            "provider", "insurance_company", "claim_number", "date_of_loss",
            "patient_first_name", "patient_last_name", "patient_middle_name",
            "policyholder_is_patient", "policyholder_first_name", "policyholder_last_name",
            "policyholder_middle_name", "service_start", "service_end", "provider_charge",
            "amount_paid", "tracking_number", "psd_sent_date",
        ]
        widgets = {
            field: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"})
            for field in ("date_of_loss", "service_start", "service_end", "psd_sent_date")
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.fields:  # View-only admin forms have no editable fields.
            return
        provider = self.fields["provider"]
        provider.queryset = (
            MedicalServiceProvider.objects.annotate(
                offices=Window(Count("pk"), partition_by=Lower("name")),
            ).order_by(Lower("name"), "address", "pk")
        )
        provider.label_from_instance = self.provider_label
        provider.empty_label = "Select a provider"
        insurer = self.fields["insurance_company"]
        insurer.queryset = (
            InsuranceCompany.objects.filter(names__is_primary=True)
            .annotate(primary_name=F("names__name")).order_by(Lower("primary_name"), "pk")
        )
        insurer.empty_label = "Select an insurance company"
        insurer.label_from_instance = lambda company: company.primary_name
        for field in ("provider_charge", "amount_paid"):
            self.fields[field].widget.attrs.update(min="0", inputmode="decimal")

    @staticmethod
    def provider_label(provider):
        if provider.offices > 1:
            return f"{provider.name} — {provider.address} (#{provider.pk})"
        return provider.name


class ProviderForm(forms.ModelForm):
    class Meta:
        model = MedicalServiceProvider
        fields = ["name", "address", "tax_id", "contact_name", "phone", "email"]
        labels = {"name": "Provider name"}
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "tax_id": forms.TextInput(attrs={"autocomplete": "off"}),
            "phone": forms.TextInput(attrs={"type": "tel"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            # Never send the stored number to the open directory, even in a hidden input.
            self.initial["tax_id"] = ""
            field = self.fields["tax_id"]
            field.required = False
            field.widget.attrs["placeholder"] = self.instance.masked_tax_id
            field.help_text = "Leave blank to keep the current ID or enter a new nine-digit ID."

    def clean_tax_id(self):
        return self.cleaned_data["tax_id"] or self.instance.tax_id


class InsuranceCompanyForm(forms.ModelForm):
    class Meta:
        model = InsuranceCompany
        fields = ["address", "contact_name", "phone"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
            "phone": forms.TextInput(attrs={"type": "tel"}),
        }


class PrimaryNameRadio(forms.CheckboxInput):
    """Represent the per-row booleans as a single native radio group."""

    input_type = "radio"

    def get_context(self, name, value, attrs):
        context = super().get_context(name, value, attrs)
        context["widget"].update(name="primary", value=name)
        return context

    def value_from_datadict(self, data, files, name):
        if hasattr(data, "getlist"):
            return data.getlist("primary") == [name]
        return data.get("primary") == name


class BaseCompanyNameFormSet(forms.BaseInlineFormSet):
    default_error_messages = {"too_few_forms": "Enter at least one company name."}

    def add_fields(self, form, index):
        super().add_fields(form, index)
        if not self.is_bound and index == 0 and not self.instance.pk:
            form.initial["is_primary"] = True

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
        primaries = []
        for form in self.forms:
            data = form.cleaned_data
            if not data or data.get("DELETE"):
                continue
            if data.get("is_primary"):
                primaries.append(form)
            key = data["name"].casefold()
            if key in seen:
                form.add_error("name", "Enter each company name only once.")
            elif key in original and original[key] != form.instance.pk:
                form.add_error("name", "This name already has its own row. Keep it there.")
            seen.add(key)
        if len(primaries) != 1:
            raise forms.ValidationError("Select one primary company name.")
        self.primary_form = primaries[0]

    @transaction.atomic
    def save(self, commit=True):
        if commit and self.initial_forms and "is_primary" in self.primary_form.changed_data:
            # Clear the old flag before Django saves rows in form order. This
            # also handles promoting a row above the old primary or deleting it.
            self.instance.names.filter(is_primary=True).exclude(
                pk=self.primary_form.instance.pk,
            ).update(is_primary=False)
        return super().save(commit=commit)


CompanyNameFormSet = forms.inlineformset_factory(
    InsuranceCompany, InsuranceCompanyName, formset=BaseCompanyNameFormSet,
    fields=["name", "is_primary"], widgets={"is_primary": PrimaryNameRadio},
    min_num=1, validate_min=True, extra=0,
)
