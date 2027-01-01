"""Preview and confirm recommendations for the checked cases on one list page."""
from collections import defaultdict

from django.contrib import messages
from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_POST

from .case_filters import CaseFilters
from .case_views import case_records, require_access
from .lifecycle import apply_recommendations, review_recommendations
from .models import CaseConflict


TITLES = {
    "suit": "Mark as potential suit",
    "closure": "Mark as potential closure",
    "resend": "Mark for PSD resend",
    "remove": "Remove recommendation",
}


def checked_cases(data):
    data["page"] = data.get("current_page", "1")
    page = CaseFilters(data).context(case_records())["page"]
    checked = data.getlist("selected")
    selected = {case.pk for case in page if str(case.pk) in checked}
    if not checked or len(selected) != len(checked) or data["page"] != str(page.number):
        raise CaseConflict("The selection changed. Review the current page and try again.")
    return selected


def label_decisions(data):
    choices = {}
    for key in data:
        if key.startswith("label_"):
            pk = key.removeprefix("label_")
            if (not pk.isdecimal() or len(pk) > 19 or pk != str(int(pk)) or len(data.getlist(key)) != 1
                    or data[key] not in ("available", "pending", "unavailable")):
                raise CaseConflict("Review the label choices and try again.")
            choices[int(pk)] = data[key]
    return choices


@never_cache
@sensitive_post_parameters()
@require_POST
@timezone.override("America/New_York")
def bulk_recommendations(request):
    if denied := require_access(request, "change"):
        return denied
    data = request.POST.copy()
    try:
        action = data.get("recommendation")
        if action not in TITLES or len(data.getlist("recommendation")) != 1:
            raise CaseConflict("Choose one recommendation.")
        selected = checked_cases(data)
        if "confirm" in data:
            if len(data.getlist("confirm")) != 1:
                raise CaseConflict("Review the selected cases and try again.")
            count = apply_recommendations(selected, action, data["confirm"], request.user, label_decisions(data))
            messages.success(request, f"Recommendations updated for {count} {'case' if count == 1 else 'cases'}.")
            return HttpResponse(status=204)
        review = review_recommendations(selected, action)
    except CaseConflict as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    except DatabaseError:
        return JsonResponse({"error": "Could not complete this request. Reload and check the cases."}, status=503)

    groups = defaultdict(list)
    for case in review["eligible"]:
        label = "New recommendation"
        if case.recommendation:
            prefix = "Remove " if action == "remove" else "Change from "
            label = prefix + case.get_recommendation_display()
        groups[False, label].append(case)
    for case, reason in review["excluded"]:
        groups[True, reason].append(case)
    return render(request, "main/recommendation_review.html", {
        "title": TITLES[action], "review": review, "total": len(selected),
        "groups": [(excluded, label, cases) for (excluded, label), cases in groups.items()],
    })
