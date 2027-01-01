from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.db.models.deletion import ProtectedError
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from config.admin import local_preview

from .case_views import can_access
from .certified_mail import available_labels
from .directory_filters import InsuranceCompanyFilters, ProviderFilters, by_status
from .forms import (
    CompanyNameFormSet, InsuranceCompanyForm, PersonalContactFormSet, ProviderContactFormSet, ProviderForm,
)
from .lifecycle import Stage, with_stages
from .models import Case, InsuranceCompany, Lawyer, MedicalServiceProvider


@never_cache
@require_safe
def dashboard(request):
    can_view_cases = can_access(request, "view")
    worklists = {}
    if can_view_cases:
        active = with_stages(Case.objects.filter(status=Case.Status.ACTIVE))
        counts = dict(active.order_by().values_list("stage").annotate(total=Count("pk")))
        worklists = {stage: counts.get(stage, 0) for stage in Stage}
    return render(request, "main/dashboard.html", {
        "active_count": sum(worklists.values()) if can_view_cases else None,
        "worklists": worklists,
        "available_count": available_labels().count() if can_view_cases else None,
        "provider_count": by_status(MedicalServiceProvider.objects.all(), "active").count(),
        "insurer_count": by_status(InsuranceCompany.objects.all(), "active").count(),
        "lawyer_count": by_status(Lawyer.objects.all(), "active").count(),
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
    return {key: request.GET[key] for key in ("q", "page", "status") if key in request.GET}


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def directory_status(request, pk, directory):
    model = {"provider": MedicalServiceProvider, "insurance_company": InsuranceCompany, "lawyer": Lawyer}[directory]
    record = get_object_or_404(model, pk=pk)
    edit_url = reverse(f"{directory}_edit", args=[pk])
    if request.method == "POST":
        action = request.POST.get("action")
        if action not in ("deactivate", "reactivate"):
            return HttpResponseBadRequest("Choose a status change.")
        # A repeated submission must never toggle the record back.
        active = action == "reactivate"
        changed = model.objects.filter(pk=pk, is_active=not active).update(is_active=active, updated_at=timezone.now())
        if changed:
            messages.success(request, f"{record} was {action}d.")
        return redirect(f"{directory}_list")

    if not record.is_active:
        return redirect(edit_url)
    counts = None
    if model is not Lawyer and can_access(request, "view"):
        counts = record.cases.aggregate(
            active=Count("pk", filter=Q(status=Case.Status.ACTIVE)),
            closed=Count("pk", filter=Q(status=Case.Status.CLOSED)),
        )
    return render(request, "main/directory_deactivate.html", {
        "record": record, "kind": directory.replace("_", " "), "edit_url": edit_url, "counts": counts,
    })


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
