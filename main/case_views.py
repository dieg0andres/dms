from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from config.admin import local_preview

from .case_filters import CaseFilters
from .forms import CaseDocumentsForm, CaseForm
from .models import Case, CaseDocument, DemandTemplate, DocumentKind


def can_access(request, action):
    if local_preview(request):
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
    return Case.objects.select_related("provider", "insurance_company")


def document_slots(case, uploads=None):
    saved = {doc.kind: doc for doc in case.documents.all()} if case else {}
    return [
        {"label": kind.label, "document": saved.get(kind), "field": uploads[kind] if uploads else None}
        for kind in DocumentKind
    ]


@never_cache
@require_safe
def case_document(request, pk, document_id):
    if denied := require_access(request, "view"):
        return denied
    document = get_object_or_404(CaseDocument, case_id=pk, pk=document_id)
    try:
        stream = document.file.open("rb")
    except FileNotFoundError:
        raise Http404("This document is unavailable.") from None
    return FileResponse(stream, as_attachment=True, filename=document.filename, content_type=document.content_type)


@never_cache
@require_POST
def case_document_delete(request, pk, document_id):
    if denied := require_access(request, "change"):
        return denied
    document = get_object_or_404(CaseDocument, case_id=pk, pk=document_id)
    if request.POST.get("revision") != document.upload_revision:
        return HttpResponse(status=409)
    try:
        document.delete_upload()
    except CaseDocument.DoesNotExist:
        return HttpResponse(status=409)
    except (OSError, DatabaseError):
        return HttpResponse(status=503)
    return HttpResponse(status=204)


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def case_list(request):
    if denied := require_access(request, "view"):
        return denied
    context = CaseFilters(request.POST).context(case_records())
    return render(request, "main/case_list.html", {**context, "can_add": can_access(request, "add")})


@never_cache
@require_safe
def case_detail(request, pk):
    if denied := require_access(request, "view"):
        return denied
    case = get_object_or_404(case_records(), pk=pk)
    return render(request, "main/case_detail.html", {
        "master": DemandTemplate.objects.filter(active=True).first(),
        "letters": case.demand_letters.all(),
        "case": case, "can_edit": can_access(request, "change"), "slots": document_slots(case),
    })


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def case_form(request, pk=None):
    if denied := require_access(request, "change" if pk is not None else "add"):
        return denied
    case = get_object_or_404(Case, pk=pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = CaseForm(data, instance=case, label_suffix="")
    uploads = CaseDocumentsForm(data, request.FILES or None, label_suffix="")
    can_view = can_access(request, "view")
    if data is not None and form.is_valid() and uploads.is_valid():
        try:
            saved = uploads.save_case(form)
        except OSError:
            uploads.add_error(None, "Could not store the documents. No changes were saved.")
        else:
            action = "updated" if case else "created"
            messages.success(request, f"{saved.case_number} was {action}.")
            if can_view:
                return redirect("case_detail", pk=saved.pk)
            return redirect("case_add")
    return render(request, "main/case_form.html", {
        "case": case, "form": form, "can_view": can_view, "charge_cap": Case.CHARGE_CAP,
        "uploads": uploads, "slots": document_slots(case, uploads),
    })
