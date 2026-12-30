import re

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower, Trim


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
    contact_name = models.CharField(max_length=200, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True)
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


class InsuranceCompany(models.Model):
    address = models.TextField(max_length=500)
    contact_name = models.CharField(max_length=200)
    phone = models.CharField("Phone number", max_length=32, blank=True)
    created_at = models.DateTimeField("Date created", auto_now_add=True)
    updated_at = models.DateTimeField("Last updated", auto_now=True)

    class Meta:
        verbose_name_plural = "insurance companies"

    def __str__(self):
        if self.pk:
            for entry in self.names.all():
                if entry.is_primary:
                    return entry.name
        return "Insurance company"


class InsuranceCompanyName(models.Model):
    company = models.ForeignKey(InsuranceCompany, related_name="names", on_delete=models.CASCADE)
    name = models.CharField(max_length=200)
    is_primary = models.BooleanField("Primary", default=False)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                "company", Lower(Trim("name")),
                name="unique_insurance_company_name",
            ),
            models.UniqueConstraint(
                fields=["company"], condition=models.Q(is_primary=True),
                name="one_primary_name_per_insurer",
            ),
        ]

    def __str__(self):
        return self.name
