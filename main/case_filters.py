from decimal import Decimal

from django import forms
from django.db import models
from django.db.models import BigIntegerField, F, Q, Value
from django.db.models.functions import Cast, Coalesce, Concat, Greatest, Least, Lower, Replace, Round

from .directory_filters import DIRECTORY_STATUSES
from .letter_filenames import MONTHS
from .lifecycle import Stage, with_stages
from .models import Case
from .table_filters import CREATED, Column, TableFilters, date_filter


def amount_filter(label):
    return forms.DecimalField(label=label, required=False, min_value=0, max_digits=12, decimal_places=2)


def status_filter(label, yes, no):
    return forms.ChoiceField(label=label, required=False, choices=[("", "All cases"), ("yes", yes), ("no", no)])


def loss_suffix(term):
    # SQLite stores dates as YYYY-MM-DD. Match the displayed year without guessing its century.
    month = term[2:5].upper()
    if len(term) == 7 and month in MONTHS and term[:2].isdigit() and term[-2:].isdigit():
        return f"{term[-2:]}-{MONTHS.index(month) + 1:02d}-{term[:2]}"


def search_cases(cases, query, *, reference_only=False):
    """Match a pasted case name, a number or individual search terms on one case."""
    name, separator, stamp = query.rpartition(" - ")
    if separator and (suffix := loss_suffix(stamp)):
        # A provider or surname may itself contain a spaced hyphen.
        return cases.alias(
            name_prefix=Concat("provider__short_name", Value(" - "), "patient_last_name")
        ).filter(name_prefix__icontains=name, date_of_loss__endswith=suffix)
    for term in query.replace(" - ", " ").split(maxsplit=7):
        match = (
            Q(case_number__icontains=term) | Q(provider__short_name__icontains=term)
            | Q(patient_last_name__icontains=term)
        )
        if suffix := loss_suffix(term):
            match |= Q(date_of_loss__endswith=suffix)
        if not reference_only:
            match |= (
                Q(claim_number__icontains=term) | Q(patient_first_name__icontains=term)
                | Q(patient_middle_name__icontains=term) | Q(provider__name__icontains=term)
                | Q(insurance_company__short_name__icontains=term)
            )
        cases = cases.filter(match)
    return cases


class CaseFilters(TableFilters):
    singular, plural = "case", "cases"
    page_size = 100
    default_order = "-created"
    status = forms.ChoiceField(label="Case status", choices=[("all", "All"), *reversed(Case.Status.choices)])
    provider_status = forms.ChoiceField(label="Provider status", required=False, choices=DIRECTORY_STATUSES)
    insurer_status = forms.ChoiceField(label="Insurer status", required=False, choices=DIRECTORY_STATUSES)
    columns = {
        "patient": Column("Patient", "patient_sort", ("patient",)),
        "provider": Column("Provider", "provider_sort", ("provider_id", "provider"), in_toolbar=True),
        "insurer": Column("Insurance company", "insurer_sort", ("insurer_id", "insurer")),
        "loss": Column("Date of loss", "date_of_loss", ("loss_from", "loss_to")),
        "created": CREATED,
        "tracking": Column("Tracking", "has_tracking", ("tracking",)),
        "generated": Column("PSD generated", "psd_generated_date", ("generated",)),
        "sent": Column("PSD sent", "psd_sent_date", ("sent",)),
        "stage": Column("Stage", "stage", ("stage",)),
        "balance": Column("Remaining balance", "balance_cents", ("balance_min", "balance_max")),
    }

    patient = forms.CharField(label="Patient name", required=False, max_length=352)
    provider_id = forms.MultipleChoiceField(label="Providers", required=False, widget=forms.CheckboxSelectMultiple)
    provider = forms.CharField(label="Or enter part of a provider name", required=False, max_length=200)
    insurer_id = forms.ChoiceField(label="Insurance company", required=False)
    insurer = forms.CharField(label="Or enter part of a company name", required=False, max_length=200)
    loss_from = date_filter("From")
    loss_to = date_filter("To")
    tracking = status_filter("Certified mail tracking number", "Assigned", "Unassigned")
    generated = status_filter("Pre-suit demand letter generated?", "Yes", "No")
    sent = status_filter("Pre-suit demand letter sent?", "Yes", "No")
    stage = forms.MultipleChoiceField(
        label="Stages", required=False, choices=Stage.choices,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "filter-options"}),
    )
    balance_min = amount_filter("Minimum ($)")
    balance_max = amount_filter("Maximum ($)")

    def __init__(self, data):
        data = data.copy()
        # Honor submissions from a case list opened before the tabs were replaced.
        status = data.get("show_status", data.get("status"))
        data["status"] = status if status in (*Case.Status.values, "all") else Case.Status.ACTIVE
        for key in ("provider_status", "insurer_status"):
            if not data.get(key):
                data[key] = "all"
        super().__init__(data)

    def clean_provider_id(self):
        return list(dict.fromkeys(self.cleaned_data["provider_id"]))

    def clean_stage(self):
        return list(dict.fromkeys(self.cleaned_data["stage"]))

    def ordering(self):
        if self.order.removeprefix("-") != "stage":
            return super().ordering()
        # Only the stage groups change direction. Keep each group oldest first.
        since = Coalesce("recommended_at", "response_at", "psd_sent_date", "created_at",
                         output_field=models.DateTimeField())
        if len(self.cleaned_data["stage"]) == 1:
            return since, "pk"
        rank = models.Case(
            *(models.When(stage=stage, then=Value(index)) for index, stage in enumerate(Stage)),
            default=Value(len(Stage)),
        )
        if self.order == "-stage":
            rank = rank.desc()
        return rank, since, "pk"

    def context(self, rows):
        context = super().context(rows)
        if any(self.data[key] != "all" for key in ("provider_status", "insurer_status")):
            context["filtered"] = True
        columns = context["columns"]
        provider = next(column for column in columns if column["key"] == "provider")
        context["provider_filter"] = provider
        context["single_provider"] = not provider["invalid"] and len(self.cleaned_data["provider_id"]) == 1
        if context["single_provider"]:
            columns.remove(provider)
        return context

    def filter_rows(self, cases, query):
        if self.cleaned_data["status"] != "all":
            cases = cases.filter(status=self.cleaned_data["status"])
        cases = with_stages(search_cases(cases, query))
        # Match the displayed name with or without a middle name. Compare the
        # capped, nonnegative Case.balance in cents to avoid SQLite float noise.
        name = Concat("patient_first_name", Value(" "), "patient_middle_name", Value(" "), "patient_last_name")
        balance = Greatest(Least("provider_charge", Case.CHARGE_CAP) - F("amount_paid"), Decimal("0"))
        cases = cases.with_benefits().alias(
            patient_sort=Lower(Replace(name, Value("  "), Value(" "))),
            provider_sort=Lower("provider__short_name"),
            insurer_sort=Lower("insurance_company__short_name"),
            has_tracking=Q(mailing_id__isnull=False),
            balance_cents=Greatest(Cast(Round(balance * 100), BigIntegerField()) - F("credited_cents"), 0),
        )
        values = self.cleaned_data
        if values["stage"]:
            cases = cases.filter(stage__in=values["stage"])
        if values["provider_status"] != "all":
            cases = cases.filter(provider__is_active=values["provider_status"] == "active")
        if values["insurer_status"] != "all":
            cases = cases.filter(insurance_company__is_active=values["insurer_status"] == "active")
        for term in values["patient"].split(maxsplit=7):
            cases = cases.filter(
                Q(patient_first_name__icontains=term) | Q(patient_middle_name__icontains=term)
                | Q(patient_last_name__icontains=term)
            )
        if values["provider_id"]:
            cases = cases.filter(provider_id__in=values["provider_id"])
        elif values["provider"]:
            name = values["provider"]
            cases = cases.filter(Q(provider__name__icontains=name) | Q(provider__short_name__icontains=name))
        if values["insurer_id"]:
            cases = cases.filter(insurance_company_id=values["insurer_id"])
        elif values["insurer"]:
            cases = cases.filter(insurance_company__short_name__icontains=values["insurer"])
        if values["loss_from"]:
            cases = cases.filter(date_of_loss__gte=values["loss_from"])
        if values["loss_to"]:
            cases = cases.filter(date_of_loss__lte=values["loss_to"])
        if values["tracking"]:
            cases = cases.filter(has_tracking=values["tracking"] == "yes")
        if values["generated"]:
            cases = cases.filter(psd_generated_date__isnull=values["generated"] == "no")
        if values["sent"]:
            cases = cases.filter(psd_sent_date__isnull=values["sent"] == "no")
        if values["balance_min"] is not None:
            cases = cases.filter(balance_cents__gte=int(values["balance_min"] * 100))
        if values["balance_max"] is not None:
            cases = cases.filter(balance_cents__lte=int(values["balance_max"] * 100))
        return cases
