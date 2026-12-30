from django import forms

from .models import InsuranceCompany, InsuranceCompanyName, MedicalServiceProvider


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
        fields = ["address", "contact_name"]
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}


class BaseCompanyNameFormSet(forms.BaseInlineFormSet):
    default_error_messages = {"too_few_forms": "Enter at least one company name."}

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
                form.add_error("name", "Enter each company name only once.")
            elif key in original and original[key] != form.instance.pk:
                form.add_error("name", "This name already has its own row. Keep it there.")
            seen.add(key)


CompanyNameFormSet = forms.inlineformset_factory(
    InsuranceCompany, InsuranceCompanyName, formset=BaseCompanyNameFormSet,
    fields=["name"], min_num=1, validate_min=True, extra=0,
)
