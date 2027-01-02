from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from config.admin import local_preview

from .case_duplicates import duplicate_review
from .case_filters import CaseFilters, search_cases
from .case_printing import print_psds
from .case_sending import mark_sent, review_sending
from .certified_mail import pending_envelopes
from .correspondence import CorrespondenceForm, save_correspondence
from .demand_pdf import PDFConversionError
from .document_print import print_pdf
from .forms import CaseDocumentsForm, CaseForm, CloseCaseForm, ReopenCaseForm
from .lifecycle import apply_recommendations, blocker, correct_response, review_recommendations, with_stages
from .models import Case, CaseConflict, CaseDocument, Correspondence, DemandTemplate, DocumentKind
from .payments import case_info, change_payment, payment_context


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
    saved = {doc.kind: doc for doc in case.documents.filter(correspondence=None)} if case else {}
    return [
        {"label": kind.label, "document": saved.get(kind), "field": uploads[kind] if uploads else None}
        for kind in DocumentKind
    ]


def documents_for_case(pk):
    return CaseDocument.objects.filter(Q(case_id=pk) | Q(correspondence__in=Correspondence.for_case(pk)))


@never_cache
@require_safe
def case_document(request, pk, document_id, revision=None):
    if denied := require_access(request, "view"):
        return denied
    document = get_object_or_404(documents_for_case(pk), pk=document_id)
    if revision is not None and revision != document.upload_revision:
        return HttpResponse(status=409)
    try:
        stream = document.file.open("rb")
    except FileNotFoundError:
        raise Http404("This document is unavailable.") from None
    if revision is not None:
        try:
            with stream:
                pdf = print_pdf(document, stream)
        except (OSError, PDFConversionError):
            return JsonResponse({
                "error": "Could not prepare this document for printing. Use Download to print the original file.",
            }, status=503)
        return HttpResponse(pdf, content_type="application/pdf",
                            headers={"Content-Disposition": 'attachment; filename="print.pdf"'})
    return FileResponse(stream, as_attachment=True, filename=document.filename, content_type=document.content_type)


@never_cache
@require_POST
def case_document_delete(request, pk, document_id):
    if denied := require_access(request, "change"):
        return denied
    document = get_object_or_404(documents_for_case(pk), pk=document_id)
    if request.POST.get("revision") != document.upload_revision:
        return HttpResponse(status=409)
    try:
        document.delete_upload(viewing_case_id=pk)
    except (CaseDocument.DoesNotExist, Correspondence.DoesNotExist, CaseConflict):
        return HttpResponse(status=409)
    except (OSError, DatabaseError):
        return HttpResponse(status=503)
    return HttpResponse(status=204)


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
@timezone.override("America/New_York")
def case_list(request):
    printing = "print_psds" in request.POST
    sending = "review_sent" in request.POST or "confirm_sent" in request.POST
    if denied := require_access(request, "change" if printing or sending else "view"):
        return denied
    if printing and sending:
        return JsonResponse({"error": "Choose only one action."}, status=400)
    can_edit = can_access(request, "change")
    data = request.POST.copy() if request.method == "POST" else {
        key: request.GET[key] for key in ("status", "provider_status", "insurer_status") if key in request.GET
    }
    if request.method != "POST" and "stage" in request.GET:
        data["stage"] = request.GET.getlist("stage")
        data["order"] = "stage"
    if printing or sending:
        data["page"] = data.get("current_page", "1")
    filters = CaseFilters(data)
    rows = case_records().with_envelopes() if can_edit else case_records()
    context = filters.context(rows)
    if printing or sending:
        checked = data.getlist("selected")
        cases = [case for case in context["page"] if str(case.pk) in checked]
        try:
            if not checked:
                raise CaseConflict("Select at least one case.")
            if len(cases) != len(checked):
                raise CaseConflict("The selection changed. Review the current page and try again.")
            if printing:
                pdf, missing = print_psds(cases)
                if pdf is None:
                    return HttpResponse(status=202)
                return HttpResponse(pdf, content_type="application/pdf", headers={
                    "Content-Disposition": 'attachment; filename="PSDs.pdf"',
                    "X-Unselected-Envelope-Cases": str(missing),
                })
            selected = [case.pk for case in cases]
            if "review_sent" in data:
                context.update(review=review_sending(selected), selected=selected)
            else:
                count, today = mark_sent(selected, data["confirm_sent"], data.get("include_shared") == "yes", request.user)
                noun = "case" if count == 1 else "cases"
                messages.success(request, f"Marked PSD as sent for {count} {noun} on {date_format(today, 'M j, Y')}.")
        except CaseConflict as exc:
            if printing:
                return JsonResponse({"error": str(exc)}, status=409)
            messages.error(request, f"{exc} No sent dates were saved.")
        if "review" not in context:
            context = filters.context(rows)
    # Keep the status controls available even if every case has been closed.
    context["show_table"] = context["show_table"] or Case.objects.exists()
    return render(request, "main/case_list.html", {
        **context, "can_edit": can_edit, "can_add": can_access(request, "add"),
    })


@never_cache
@require_safe
@transaction.atomic
def case_detail(request, pk):
    if denied := require_access(request, "view"):
        return denied
    case = get_object_or_404(with_stages(case_records().with_envelopes().with_benefits()), pk=pk)
    history = list(case.history.all())
    can_change = can_access(request, "change")
    wants_resend = case.recommendation == Case.Recommendation.RESEND
    can_assign = can_change and not case.is_closed and (
        (not case.mailing_id and not case.psd_sent_date)
        or (wants_resend and not case.preparing_resend and not case.response_at)
    )
    closure = history[0] if case.is_closed else None
    slots = document_slots(case)
    can_edit = can_change and not case.is_closed
    letters = list(case.demand_letters.prefetch_related("deliveries"))
    for letter in letters:
        letter.archived = letter.tracking_number != case.tracking_number and bool(letter.deliveries.all())
        letter.blocked = case.response_blocks_letter(letter)
    payments = payment_context(case)
    actions = [(key, label) for key, label in Case.Recommendation.choices if not blocker(case, key)]
    if case.recommendation:
        actions.append(("remove", "Remove recommendation"))
    return render(request, "main/case_detail.html", {
        "master": DemandTemplate.objects.filter(active=True).first(),
        "can_assign": can_assign,
        "envelopes": pending_envelopes(case.insurance_company_id) if can_assign else [],
        "letters": letters, "mailings": case.deliveries.all(),
        "wants_resend": wants_resend,
        "case": case, "can_edit": can_edit, "slots": slots, "recommendations": actions,
        "correspondence_form": CorrespondenceForm(case) if can_edit else None,
        **payments,
        "has_documents": bool(payments["replies"]) or any(slot["document"] for slot in slots),
        "history": history, "closure": closure,
        "reopen": ReopenCaseForm(initial={"closure_id": closure.pk}, label_suffix="") if can_change and closure else None,
    })


@never_cache
@sensitive_post_parameters()
@require_POST
def case_recommend(request, pk):
    if denied := require_access(request, "change"):
        return denied
    action = request.POST.get("action")
    try:
        review = review_recommendations({pk}, action)
        if review["excluded"]:
            raise CaseConflict(review["excluded"][0][1])
        if request.POST.get("state") != review["eligible"][0].updated_at.isoformat():
            raise CaseConflict("The case changed. Review it before choosing a recommendation.")
        if review["canceled"] and request.POST.get("envelope") != review["canceled"][0].mailing.revision:
            raise CaseConflict("The pending envelope changed. Review the replacement before canceling.")
        decisions = {label.pk: request.POST.get(f"label_{label.pk}", "pending") for label in review["labels"]}
        apply_recommendations({pk}, action, review["revision"], request.user, decisions)
    except CaseConflict as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Recommendation removed." if action == "remove" else "Recommendation saved.")
        if review["canceled"]:
            messages.warning(request, "Remove the canceled PSD from any prepared envelope.")
    return redirect("case_detail", pk=pk)


@never_cache
@require_POST
def case_response(request, pk, entry_id):
    if denied := require_access(request, "change"):
        return denied
    try:
        correct_response(pk, entry_id, request.POST.get("response"), request.POST.get("state"), request.user)
    except Case.DoesNotExist:
        raise Http404 from None
    except CaseConflict as exc:
        messages.error(request, str(exc))
        return redirect("case_detail", pk=pk)
    return redirect(reverse("case_detail", args=[pk]) + f"#correspondence-{entry_id}")


@never_cache
@sensitive_post_parameters()
@require_POST
def case_correspondence(request, pk, entry_id=None, payment=False):
    if denied := require_access(request, "change"):
        return denied
    try:
        if payment:
            entry = change_payment(pk, entry_id, request.POST, request.user)
        else:
            entry = save_correspondence(pk, entry_id, request.POST, request.FILES, request.user)
    except Case.DoesNotExist:
        raise Http404 from None
    except CaseConflict as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=400)
    except (OSError, DatabaseError):
        return JsonResponse({"error": "Could not save the correspondence. No changes were saved."}, status=503)
    return JsonResponse({"entry": entry.pk, "owner": reverse("case_detail", args=[entry.case_id])})


@never_cache
@sensitive_post_parameters()
@require_POST
def payment_cases(request):
    if denied := require_access(request, "change"):
        return denied
    cases = case_records().with_benefits().filter(status=Case.Status.ACTIVE)
    results = search_cases(cases, request.POST.get("q", "").strip()[:400])
    return JsonResponse({"cases": [case_info(case, search=True) for case in results[:30]]})


@never_cache
@sensitive_post_parameters()
@require_POST
def case_reopen(request, pk):
    if denied := require_access(request, "change"):
        return denied
    case = get_object_or_404(Case, pk=pk)
    form = ReopenCaseForm(request.POST)
    if request.POST.get("confirm") == "yes" and form.is_valid():
        try:
            case.reopen(actor=request.user, **form.cleaned_data)
        except CaseConflict as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Case reopened.")
            return redirect("case_edit", pk=pk)
    return redirect("case_detail", pk=pk)


@never_cache
@sensitive_post_parameters()
@require_POST
def case_duplicate_check(request):
    if denied := require_access(request, "add") or require_access(request, "view"):
        return denied
    form = CaseForm(request.POST)
    confirmation = request.POST.get("confirm_duplicate", "")
    if not form.is_valid() or not (review := duplicate_review(form.instance, confirmation)):
        return HttpResponse(status=204)
    return render(request, "main/case_duplicate_review.html", {
        "review": review, "add_another": request.POST.get("action") == "add_another",
    })


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "POST"])
def case_form(request, pk=None):
    if denied := require_access(request, "change" if pk is not None else "add"):
        return denied
    case = get_object_or_404(Case.objects.select_related("provider").with_envelopes(), pk=pk) if pk is not None else None
    if case and case.is_closed:
        messages.error(request, "This case is closed. Reopen it before making changes.")
        return redirect("case_detail", pk=pk)
    data = request.POST if request.method == "POST" else None
    closing = case is not None and request.POST.get("action") == "close"
    closure = CloseCaseForm(data if closing else None, label_suffix="") if case else None
    # ModelForm validation can change the instance even when edits aren't saved.
    saved_name = case.case_name if case else None
    form = CaseForm(data, instance=case, label_suffix="")
    uploads = CaseDocumentsForm(data, request.FILES or None, label_suffix="")
    can_view = can_access(request, "view")
    if case is None and not form.is_bound and can_view:
        # Use creation order so edits and mailings don't change the next case's defaults.
        latest = Case.objects.order_by("-pk").values(
            "provider", "insurance_company", "claim_number", "date_of_loss",
        ).first()
        if latest:
            for field in ("provider", "insurance_company"):
                if not form.fields[field].queryset.filter(pk=latest[field]).exists():
                    del latest[field]
            form.initial.update(latest)
            if "provider" in latest and "insurance_company" in latest:
                form.fields["patient_first_name"].widget.attrs["autofocus"] = True
    valid = data is not None and form.is_valid() and uploads.is_valid() and (not closing or closure.is_valid())
    add_another = case is None and request.POST.get("action") == "add_another"
    review = None
    if valid and case is None and can_view:
        review = duplicate_review(form.instance, data.get("confirm_duplicate", ""))
    if valid and not review:
        try:
            saved = uploads.save_case(form, actor=request.user, closure=closure if closing else None)
        except CaseConflict as exc:
            messages.error(request, str(exc))
            return redirect("case_detail", pk=pk)
        except ValidationError as exc:
            (closure if closing else form).add_error(None, exc.messages)
        except OSError:
            uploads.add_error(None, "Could not store the documents. No changes were saved.")
        else:
            if not can_view or add_another:
                messages.success(request, f"Case created · {saved.case_number}")
                return redirect("case_add")
            action = "closed" if closing else "updated" if case else "created"
            # The destination page identifies the case. Keep names out of message cookies.
            messages.success(request, f"Case {action}.")
            if "psd_sent_date" in form.changed_data and case and case.mailing_id and len(case.mailing.date_members) > 1:
                messages.success(request, f"Updated the sent date for all {len(case.mailing.date_members)} cases.")
            return redirect("case_detail", pk=saved.pk)
    return render(request, "main/case_form.html", {
        "case": case, "saved_name": saved_name, "form": form, "can_view": can_view, "charge_cap": Case.CHARGE_CAP,
        "uploads": uploads, "slots": document_slots(case, uploads), "closure": closure,
        "replies": CaseDocument.objects.filter(correspondence__in=Correspondence.for_case(pk)).select_related("correspondence").order_by(
            "-correspondence__received_at", "-correspondence_id", "pk",
        ) if case else [],
        "review": review, "add_another": add_another,
    })
