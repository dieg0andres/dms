from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Prefetch, Q
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods, require_POST

from . import certified_mail
from .case_filters import search_cases
from .case_views import can_access, require_access
from .models import Case, CaseConflict, CertifiedMail


LABEL_ACTIONS = {
    "mark_lost": "Label marked as lost.",
    "restore": "Label restored to available inventory.",
    "confirm_restore_unavailable": "Label restored to available inventory.",
    "resolve_available": "Label returned to available inventory.",
    "resolve_unavailable": "Label marked as unavailable.",
}


@never_cache
@sensitive_post_parameters()
@require_http_methods(["GET", "HEAD", "POST"])
def directory(request):
    adding = request.method == "POST" and "numbers" in request.POST
    actions = [name for name in LABEL_ACTIONS if name in request.POST]
    if denied := require_access(request, "change" if adding or actions else "view"):
        return denied
    rejected = []
    if actions:
        action = actions[0]
        if adding or len(actions) != 1 or len(request.POST.getlist(action)) != 1:
            return HttpResponseBadRequest("Choose a single label action.")
        try:
            label_id = int(request.POST[action])
        except ValueError:
            return HttpResponseBadRequest("Invalid label.")
        try:
            if action == "confirm_restore_unavailable":
                certified_mail.restore_unavailable(label_id)
            elif action.startswith("resolve_"):
                certified_mail.resolve_label(label_id, action.removeprefix("resolve_"))
            else:
                certified_mail.change_label_status(label_id, lost=action == "mark_lost")
        except CaseConflict as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, LABEL_ACTIONS[action])
    elif adding:
        added, rejected = certified_mail.add_numbers(request.POST["numbers"])
        if added:
            messages.success(request, f"Added {added} tracking number{'s' if added != 1 else ''}.")
        if not rejected:
            if not added:
                messages.error(request, "Enter at least one tracking number.")
            return redirect("certified_mail")

    labels = CertifiedMail.objects.all()
    available = certified_mail.available_labels().count()
    query = request.POST.get("q", "").strip()
    if query:
        number = "".join(query.split())
        # Search a spaced tracking number as a unit, not as several short case numbers.
        matching_cases = search_cases(Case.objects.all(), number if number.isdigit() else query, reference_only=True)
        labels = labels.filter(
            Q(number__contains=number) | Q(cases__insurance_company__short_name__icontains=query)
            | Q(cases__in=matching_cases) | Q(deliveries__case__in=matching_cases)
            | Q(deliveries__case__insurance_company__short_name__icontains=query)
        )
    # During resend preparation a case's sent date still belongs to its previous label.
    sent = Q(sent_on__isnull=False) | Q(Exists(Case.objects.filter(
        mailing_id=OuterRef("pk"), psd_sent_date__isnull=False, preparing_resend=False,
    )))
    statuses = {
        "All": Q(), "Available": certified_mail.AVAILABLE,
        "Assigned": Q(cases__isnull=False) & ~sent,
        "Sent": sent,
        "Pending review": Q(disposition="pending"),
        "Unavailable": Q(disposition="unavailable"),
        "Lost": certified_mail.LOST,
    }
    status = request.POST.get("show_status", request.POST.get("status", "All"))
    if status not in statuses:
        status = "All"
    cases = Case.objects.select_related("provider", "insurance_company").only(
        "case_number", "mailing_id", "status", "psd_sent_date", "preparing_resend", "insurance_company__short_name",
        "provider__short_name", "patient_last_name", "date_of_loss",
    )
    page_number = request.POST.get("current_page" if actions else "page")
    labels = labels.filter(statuses[status]).distinct().prefetch_related(
        Prefetch("cases", queryset=cases), Prefetch("deliveries__case", queryset=cases),
    )
    page = Paginator(labels, 25).get_page(page_number)
    for label in page:
        # The original mailing stays searchable even when some cases move to a replacement.
        label.linked_cases = list(dict.fromkeys(label.members + [record.case for record in label.deliveries.all()]))
    return render(request, "main/certified_mail.html", {
        "can_edit": can_access(request, "change"), "available": available, "rejected": rejected,
        "query": query, "statuses": statuses, "status": status,
        "page": page, "has_unavailable": any(label.status == "Unavailable" for label in page),
    })


@never_cache
@sensitive_post_parameters()
@require_POST
def case_mailing(request, pk):
    if denied := require_access(request, "change"):
        return denied
    try:
        result = certified_mail.change_mailing(
            pk, request.POST.get("action"), request.POST.get("insurer"), request.POST.get("revision"),
            actor=request.user, decision=request.POST.get("label_decision", "available"),
        )
    except Case.DoesNotExist:
        raise Http404("This case is unavailable.") from None
    except CaseConflict as exc:
        messages.error(request, str(exc), extra_tags="demand")
    else:
        messages.success(request, result, extra_tags="demand")
    return redirect(reverse("case_detail", args=[pk]) + "#pre-suit-demand")
