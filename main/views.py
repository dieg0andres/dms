from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from .forms import ProviderForm
from .models import MedicalServiceProvider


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
        provider.delete()
        messages.success(request, f"{provider.name} was deleted.")
        return redirect("provider_list")
    return render(request, "main/provider_delete.html", {"provider": provider})
