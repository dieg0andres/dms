from dataclasses import dataclass
from decimal import Decimal

from django import forms
from django.core.paginator import Paginator
from django.utils.formats import date_format

from .forms import directory_label, directory_records
from .models import InsuranceCompany, MedicalServiceProvider


@dataclass(frozen=True)
class Column:
    label: str
    ordering: str
    fields: tuple[str, ...]
    in_toolbar: bool = False


CREATED = Column("Date created", "created_at", ("created_from", "created_to"))


def directory_options(model, name_field, prompt):
    records = directory_records(model, name_field).only(name_field, "address", "is_active")
    options = [(str(record.pk), directory_label(record)) for record in records]
    return [("", prompt), *options] if prompt else options


def date_filter(label):
    return forms.DateField(label=label, required=False, widget=forms.DateInput(attrs={"type": "date"}))


def filter_label(fields, cleaned_data):
    values = [cleaned_data[field.name] for field in fields]
    if values[0] and isinstance(fields[0].field, forms.MultipleChoiceField):
        if len(values[0]) > 1:
            return f"{len(values[0])} {fields[0].label.lower()}"
        values[0] = values[0][0]
    if len(values) == 1:
        if values[0] and isinstance(fields[0].field, forms.ChoiceField):
            return dict(fields[0].field.choices)[values[0]]
        return values[0]
    if isinstance(fields[0].field, forms.ChoiceField):
        selected, text = values
        if selected:
            return dict(fields[0].field.choices)[selected]
        return f"Contains “{text}”" if text else ""
    low, high = values
    if low is None and high is None:
        return ""
    money = isinstance(low if low is not None else high, Decimal)

    def display(value):
        return f"${value:,.2f}" if money else date_format(value, "M j, Y")

    if low is None:
        return f"Up to {display(high)}" if money else f"Through {display(high)}"
    if high is None:
        return f"At least {display(low)}" if money else f"From {display(low)}"
    if low == high:
        return display(low)
    return f"{display(low)} – {display(high)}"


class TableFilters(forms.Form):
    """One POST form for search, column filters, ordering and paging."""

    page_size = 25
    created_from = date_filter("From")
    created_to = date_filter("To")

    def __init__(self, data):
        data = data.copy()
        clear = data.get("clear")
        if clear in self.columns:
            for field in self.columns[clear].fields:
                data.pop(field, None)
        super().__init__(data, label_suffix="")
        if "provider_id" in self.fields:
            field = self.fields["provider_id"]
            prompt = None if isinstance(field, forms.MultipleChoiceField) else "Select a provider"
            field.choices = directory_options(MedicalServiceProvider, "short_name", prompt)
        if "insurer_id" in self.fields:
            self.fields["insurer_id"].choices = directory_options(
                InsuranceCompany, "short_name", "Select an insurance company",
            )
        self.order = data.get("sort", data.get("order", self.default_order))
        if self.order.removeprefix("-") not in self.columns:
            self.order = self.default_order

    def clean(self):
        values = super().clean()
        for column in self.columns.values():
            if len(column.fields) != 2:
                continue
            first, second = column.fields
            left, right = values.get(first), values.get(second)
            if isinstance(self.fields[first], forms.ChoiceField):
                if left and right:
                    self.add_error(second, "Clear the selection or the text to use one filter.")
            elif left is not None and right is not None and left > right:
                message = ("Maximum must be at least the minimum." if isinstance(left, Decimal)
                           else "End date must be on or after the start date.")
                self.add_error(second, message)
        return values

    def headers(self):
        for key, column in self.columns.items():
            fields = [self[name] for name in column.fields]
            invalid = any(field.errors for field in fields)
            summary = "Check filter" if invalid else filter_label(fields, self.cleaned_data)
            yield {
                "key": key, "label": column.label, "fields": fields,
                "summary": summary, "invalid": invalid, "in_toolbar": column.in_toolbar,
                "sorted": self.order.removeprefix("-") == key,
                "descending": self.order == f"-{key}",
                "next_order": f"-{key}" if self.order == key else key,
            }

    def ordering(self):
        field = self.columns[self.order.removeprefix("-")].ordering
        if self.order.startswith("-"):
            return f"-{field}", "-pk"
        return field, "pk"

    def context(self, rows):
        query = self.data.get("q", "").strip()
        if self.is_valid():
            rows = self.filter_rows(rows, query)
            if self.cleaned_data["created_from"]:
                rows = rows.filter(created_at__date__gte=self.cleaned_data["created_from"])
            if self.cleaned_data["created_to"]:
                rows = rows.filter(created_at__date__lte=self.cleaned_data["created_to"])
            rows = rows.order_by(*self.ordering())
        else:
            rows = rows.none()
        page = Paginator(rows, self.page_size).get_page(self.data.get("page"))
        columns = list(self.headers())
        filtered = any(column["summary"] for column in columns)
        return {
            "page": page, "query": query, "filters": self, "columns": columns, "filtered": filtered,
            "tags": [column for column in columns if column["summary"] and not column["in_toolbar"]],
            "show_table": bool(page.paginator.count or query or filtered),
        }
