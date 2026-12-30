from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import F, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_safe

from config.admin import local_admin_preview

from .forms import CaseForm
from .models import Case


def can_access(request, action):
    if local_admin_preview(request):
        return True
    user = request.user
    return user.is_active and user.is_staff and (
        user.has_perm(f"main.{action}_case")
        or (action == "view" and user.has_perm("main.change_case"))
    )


def require_access(request, action):
    if can_access(request, action):
        return None
    if request.user.is_anonymous:
        return redirect_to_login(request.path, reverse("admin:login"))
    raise PermissionDenied


def case_records():
    # Join only the current primary name. Other names never enter case results or search.
    return (
        Case.objects.select_related("provider")
        .filter(insurance_company__names__is_primary=True)
        .annotate(insurer_name=F("insurance_company__names__name"))
    )


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def case_list(request):
    if denied := require_access(request, "view"):
        return denied
    # Keep patient and claim searches out of URLs, history and access logs.
    query = request.POST.get("q", "").strip()
    cases = case_records()
    for term in query.split(maxsplit=7):
        cases = cases.filter(
            Q(case_number__icontains=term) | Q(claim_number__icontains=term)
            | Q(patient_first_name__icontains=term) | Q(patient_last_name__icontains=term)
            | Q(patient_middle_name__icontains=term) | Q(provider__name__icontains=term)
            | Q(insurer_name__icontains=term)
        )
    page = Paginator(cases, 25).get_page(request.POST.get("page"))
    return render(request, "main/case_list.html", {
        "page": page, "query": query, "can_add": can_access(request, "add"),
    })


@never_cache
@require_safe
def case_detail(request, pk):
    if denied := require_access(request, "view"):
        return denied
    case = get_object_or_404(case_records(), pk=pk)
    return render(request, "main/case_detail.html", {
        "case": case, "can_edit": can_access(request, "change"),
    })


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def case_form(request, pk=None):
    if denied := require_access(request, "change" if pk is not None else "add"):
        return denied
    case = get_object_or_404(Case, pk=pk) if pk is not None else None
    form = CaseForm(request.POST if request.method == "POST" else None, instance=case, label_suffix="")
    can_view = can_access(request, "view")
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        action = "updated" if case else "created"
        messages.success(request, f"{saved.case_number} was {action}.")
        if can_view:
            return redirect("case_detail", pk=saved.pk)
        return redirect("case_add")
    return render(request, "main/case_form.html", {
        "case": case, "form": form, "can_view": can_view, "charge_cap": Case.CHARGE_CAP,
    })
