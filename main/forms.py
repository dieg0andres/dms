from django import forms

from .models import MedicalServiceProvider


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
