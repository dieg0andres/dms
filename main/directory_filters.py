import re

from django import forms
from django.db.models import Count, Exists, F, OuterRef, Q
from django.db.models.functions import Lower, Right

from .models import InsuranceCompanyName, InsuranceCompanyPersonalContact, MedicalServiceProviderContact
from .table_filters import CREATED, Column, TableFilters


ADDRESS = Column("Address", "address_sort", ("address",))
DIRECTORY_STATUSES = (("active", "Active"), ("inactive", "Inactive"), ("all", "All"))


def selected_status(data):
    status = data.get("show_status", data.get("status"))
    return status if status in dict(DIRECTORY_STATUSES) else "active"


def by_status(rows, status):
    return rows if status == "all" else rows.filter(is_active=status == "active")


class DirectoryFilters(TableFilters):
    address = forms.CharField(label="Address", max_length=500, required=False)
    contact_status = forms.ChoiceField(
        label="Contacts", required=False,
        choices=[("", "Any number of contacts"), ("with", "Has contacts"), ("without", "No contacts")],
    )
    contacts = forms.CharField(
        label="Or search contact details", max_length=254, required=False,
        widget=forms.TextInput(attrs={"placeholder": "Name, phone, email or position"}),
    )

    def __init__(self, data):
        super().__init__(data)
        self.status = selected_status(data)
        self.fields["contact_status"].label = self.columns["contacts"].label

    def context(self, rows):
        context = super().context(by_status(rows, self.status))
        # Keep the tabs accessible when the last active record is deactivated.
        context["show_table"] = context["show_table"] or rows.exists()
        return {**context, "status": self.status, "statuses": DIRECTORY_STATUSES}

    def matching_contacts(self, term):
        # Count all contacts on the record even when only one matches the filter.
        return Exists(self.contact_rows.filter(
            Q(name__icontains=term) | Q(phone__icontains=term)
            | Q(email__icontains=term) | Q(position__icontains=term)
        ))

    def filter_rows(self, rows, query):
        values = self.cleaned_data
        rows = rows.alias(address_sort=Lower("address"))
        if self.order.removeprefix("-") == "contacts":
            rows = rows.alias(contact_count=Count(self.contact_relation))
        if query:
            rows = rows.filter(
                self.name_or_contact(query) | Q(address__icontains=query) | self.matching_contacts(query)
            )
        if values["address"]:
            rows = rows.filter(address__icontains=values["address"])
        if values["contact_status"] == "with":
            rows = rows.filter(Exists(self.contact_rows))
        elif values["contact_status"] == "without":
            rows = rows.filter(~Exists(self.contact_rows))
        elif values["contacts"]:
            rows = rows.filter(self.matching_contacts(values["contacts"]))
        return rows.prefetch_related(self.contact_relation)


class ProviderFilters(DirectoryFilters):
    singular, plural = "provider", "providers"
    default_order = "provider"
    contact_relation = "contacts"
    contact_rows = MedicalServiceProviderContact.objects.filter(provider_id=OuterRef("pk"))
    columns = {
        "provider": Column("Short name", "name_sort", ("provider_id", "provider")),
        "address": ADDRESS,
        "contacts": Column("Contacts", "contact_count", ("contact_status", "contacts")),
        "tax_id": Column("Tax ID", "visible_tax_id", ("tax_id",)),
        "created": CREATED,
    }
    provider_id = forms.ChoiceField(label="Provider", required=False)
    provider = forms.CharField(label="Or enter part of a provider name", required=False, max_length=200)
    tax_id = forms.CharField(label="Tax ID", required=False, max_length=11)

    def __init__(self, data, *, show_tax_ids):
        super().__init__(data)
        self.show_tax_ids = show_tax_ids
        if not show_tax_ids:
            self.fields["tax_id"].label = "Last four digits of Tax ID"
            self.fields["tax_id"].widget.attrs["maxlength"] = 4

    def clean_tax_id(self):
        digits = self.cleaned_data["tax_id"].replace("-", "")
        limit = 9 if self.show_tax_ids else 4
        if self.cleaned_data["tax_id"] and (not re.fullmatch("[0-9]+", digits) or len(digits) > limit):
            raise forms.ValidationError(f"Enter up to {limit} digits.")
        return digits

    def name_or_contact(self, term):
        return Q(short_name__icontains=term) | Q(name__icontains=term)

    def filter_rows(self, rows, query):
        rows = super().filter_rows(rows, query).alias(
            name_sort=Lower("short_name"),
            visible_tax_id=F("tax_id") if self.show_tax_ids else Right("tax_id", 4),
        )
        values = self.cleaned_data
        if values["provider_id"]:
            rows = rows.filter(pk=values["provider_id"])
        elif values["provider"]:
            rows = rows.filter(self.name_or_contact(values["provider"]))
        if values["tax_id"]:
            rows = rows.filter(visible_tax_id__contains=values["tax_id"])
        return rows


class InsuranceCompanyFilters(DirectoryFilters):
    singular, plural = "company", "companies"
    default_order = "insurer"
    contact_relation = "personal_contacts"
    contact_rows = InsuranceCompanyPersonalContact.objects.filter(company_id=OuterRef("pk"))
    columns = {
        "insurer": Column("Short name", "name_sort", ("insurer_id", "insurer")),
        "address": ADDRESS,
        "official": Column("Official contact", "official_sort", ("official",)),
        "contacts": Column("Personal contacts", "contact_count", ("contact_status", "contacts")),
        "created": CREATED,
    }
    insurer_id = forms.ChoiceField(label="Insurance company", required=False)
    insurer = forms.CharField(label="Or enter part of a company name", required=False, max_length=200)
    official = forms.CharField(label="Official contact name or phone", required=False, max_length=200)

    def official_match(self, term):
        return Q(contact_name__icontains=term) | Q(phone__icontains=term)

    def name_or_contact(self, term):
        names = InsuranceCompanyName.objects.filter(company_id=OuterRef("pk"), name__icontains=term)
        return Q(short_name__icontains=term) | self.official_match(term) | Exists(names)

    def filter_rows(self, rows, query):
        rows = super().filter_rows(rows, query).alias(
            name_sort=Lower("short_name"), official_sort=Lower("contact_name"),
        )
        values = self.cleaned_data
        if values["insurer_id"]:
            rows = rows.filter(pk=values["insurer_id"])
        elif values["insurer"]:
            rows = rows.filter(short_name__icontains=values["insurer"])
        if values["official"]:
            rows = rows.filter(self.official_match(values["official"]))
        return rows
