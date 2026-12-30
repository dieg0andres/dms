from django.contrib import messages
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.db.models.deletion import ProtectedError
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from .forms import CompanyNameFormSet, InsuranceCompanyForm, ProviderForm
from .models import InsuranceCompany, InsuranceCompanyName, MedicalServiceProvider


@require_safe
def dashboard(request):
    return render(request, "main/dashboard.html")


@never_cache
@require_safe
def provider_list(request):
    query = request.GET.get("q", "").strip()
    providers = MedicalServiceProvider.objects.order_by(Lower("name"), "pk")
    if query:
        providers = providers.filter(
            Q(name__icontains=query)
            | Q(address__icontains=query)
            | Q(contact_name__icontains=query)
            | Q(phone__icontains=query)
            | Q(email__icontains=query)
        )
    page = Paginator(providers, 25).get_page(request.GET.get("page"))
    return render(request, "main/provider_list.html", {
        "page": page,
        "query": query,
    })


@never_cache
@sensitive_post_parameters("tax_id")
@require_http_methods(["GET", "POST"])
def provider_form(request, pk=None):
    provider = get_object_or_404(MedicalServiceProvider, pk=pk) if pk is not None else None
    form = ProviderForm(
        request.POST if request.method == "POST" else None,
        instance=provider,
        label_suffix="",
    )
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        action = "updated" if provider else "added"
        messages.success(request, f"{saved.name} was {action}.")
        return redirect("provider_list")
    return render(request, "main/provider_form.html", {"form": form, "provider": provider})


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
            messages.success(request, f"{provider.name} was deleted.")
        return redirect("provider_list")
    return render(request, "main/provider_delete.html", {"provider": provider})


@never_cache
@require_safe
def insurance_company_list(request):
    query = request.GET.get("q", "").strip()
    primary = InsuranceCompanyName.objects.filter(company=OuterRef("pk"), is_primary=True)
    companies = InsuranceCompany.objects.annotate(
        primary_name=Subquery(primary.values("name")[:1]),
    ).order_by(Lower("primary_name"), "pk")
    if query:
        companies = companies.filter(
            Q(names__name__icontains=query)
            | Q(address__icontains=query)
            | Q(contact_name__icontains=query)
            | Q(phone__icontains=query)
        ).distinct()
    page = Paginator(companies, 25).get_page(request.GET.get("page"))
    return render(request, "main/insurance_company_list.html", {"page": page, "query": query})


@never_cache
@require_http_methods(["GET", "POST"])
def insurance_company_form(request, pk=None):
    company = get_object_or_404(InsuranceCompany, pk=pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = InsuranceCompanyForm(data, instance=company, label_suffix="")
    names = CompanyNameFormSet(data, instance=form.instance)
    if data is not None and form.is_valid() and names.is_valid():
        with transaction.atomic():
            saved = form.save()
            names.save()
        action = "updated" if company else "added"
        messages.success(request, f"{saved} was {action}.")
        return redirect("insurance_company_list")
    return render(request, "main/insurance_company_form.html", {
        "form": form, "names": names, "company": company,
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
