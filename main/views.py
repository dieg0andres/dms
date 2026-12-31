from django.contrib import messages
from django.db import transaction
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from config.admin import local_preview

from .case_views import can_access
from .certified_mail import available_labels
from .directory_filters import InsuranceCompanyFilters, ProviderFilters
from .forms import (
    CompanyNameFormSet, InsuranceCompanyForm, PersonalContactFormSet, ProviderContactFormSet, ProviderForm,
)
from .models import Case, InsuranceCompany, MedicalServiceProvider


@never_cache
@require_safe
def dashboard(request):
    can_view_cases = can_access(request, "view")
    return render(request, "main/dashboard.html", {
        "active_count": Case.objects.filter(status=Case.Status.ACTIVE).count() if can_view_cases else None,
        "available_count": available_labels().count() if can_view_cases else None,
    })


def can_view_provider_tax_ids(request):
    # The directory itself is open, even outside the local preview.
    user = request.user
    return local_preview(request) or (
        user.is_active and user.is_staff and user.has_perm("main.change_medicalserviceprovider")
    )


def directory_data(request):
    # Keep old search and page links working. New filters use POST so contact
    # details and tax IDs stay out of URLs and request logs.
    if request.method == "POST":
        return request.POST
    return {key: request.GET[key] for key in ("q", "page") if key in request.GET}


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def provider_list(request):
    show_tax_ids = can_view_provider_tax_ids(request)
    filters = ProviderFilters(directory_data(request), show_tax_ids=show_tax_ids)
    context = filters.context(MedicalServiceProvider.objects.all())
    return render(request, "main/provider_list.html", {**context, "show_tax_ids": show_tax_ids})


@never_cache
@sensitive_post_parameters("tax_id")
@require_http_methods(["GET", "POST"])
def provider_form(request, pk=None):
    provider = get_object_or_404(MedicalServiceProvider, pk=pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = ProviderForm(data, instance=provider, label_suffix="", show_tax_id=can_view_provider_tax_ids(request))
    contacts = ProviderContactFormSet(
        data, instance=form.instance, page_number=request.GET.get("contacts"), form_kwargs={"label_suffix": ""},
    )
    if data is not None and all([form.is_valid(), contacts.is_valid()]):
        with transaction.atomic():
            saved = form.save()
            contacts.save()
        action = "updated" if provider else "added"
        messages.success(request, f"{saved.short_name} was {action}.")
        return redirect("provider_list")
    return render(request, "main/provider_form.html", {"form": form, "contacts": contacts, "provider": provider})


@never_cache
@require_http_methods(["GET", "POST"])
def provider_delete(request, pk):
    provider = get_object_or_404(MedicalServiceProvider, pk=pk)
    if request.method == "POST":
        try:
            provider.delete()
        except ProtectedError:
            messages.error(request, "This provider is linked to a case and cannot be deleted.")
        else:
            messages.success(request, f"{provider.short_name} was deleted.")
        return redirect("provider_list")
    return render(request, "main/provider_delete.html", {"provider": provider})


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def insurance_company_list(request):
    filters = InsuranceCompanyFilters(directory_data(request))
    return render(request, "main/insurance_company_list.html", filters.context(InsuranceCompany.objects.all()))


@never_cache
@require_http_methods(["GET", "POST"])
def insurance_company_form(request, pk=None):
    company = get_object_or_404(InsuranceCompany, pk=pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = InsuranceCompanyForm(data, instance=company, label_suffix="")
    names = CompanyNameFormSet(data, instance=form.instance)
    contacts = PersonalContactFormSet(
        data, instance=form.instance, page_number=request.GET.get("contacts"), form_kwargs={"label_suffix": ""},
    )
    if data is not None and all([form.is_valid(), names.is_valid(), contacts.is_valid()]):
        with transaction.atomic():
            saved = form.save()
            names.save()
            contacts.save()
        action = "updated" if company else "added"
        messages.success(request, f"{saved} was {action}.")
        return redirect("insurance_company_list")
    return render(request, "main/insurance_company_form.html", {
        "form": form, "names": names, "contacts": contacts, "company": company,
    })


@never_cache
@require_http_methods(["GET", "POST"])
def insurance_company_delete(request, pk):
    company = get_object_or_404(InsuranceCompany.objects.prefetch_related("names"), pk=pk)
    if request.method == "POST":
        label = str(company)
        try:
            company.delete()
        except ProtectedError:
            messages.error(request, "This insurance company is linked to a case and cannot be deleted.")
        else:
            messages.success(request, f"{label} was deleted.")
        return redirect("insurance_company_list")
    return render(request, "main/insurance_company_delete.html", {"company": company})
