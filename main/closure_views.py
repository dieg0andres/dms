from django.contrib import messages
from django.db.models.deletion import ProtectedError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from .case_views import can_access, require_access
from .forms import ClosureReasonForm
from .models import ClosureReason


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def reasons(request, pk=None):
    editing = pk is not None
    if denied := require_access(request, "change" if editing or request.method == "POST" else "view"):
        return denied
    reason = get_object_or_404(ClosureReason, pk=pk) if editing else None
    data = request.POST if request.method == "POST" else None
    form = ClosureReasonForm(data, instance=reason, label_suffix="")
    if data is not None and form.is_valid():
        saved = form.save()
        messages.success(request, f"“{saved.name}” was {'updated' if editing else 'added'}.")
        return redirect("closure_reasons")
    return render(request, "main/closure_reasons.html", {
        "reason": reason, "form": form, "can_edit": can_access(request, "change"),
        "available": ClosureReason.objects.filter(retired=False),
        "retired": ClosureReason.objects.filter(retired=True),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def remove_reason(request, pk):
    if denied := require_access(request, "change"):
        return denied
    reason = get_object_or_404(ClosureReason, pk=pk, retired=False)
    if request.method == "POST":
        # PROTECT also covers a reason first used after the confirmation page opened.
        try:
            reason.delete()
        except ProtectedError:
            reason.retired = True
            reason.save(update_fields=["retired"])
            messages.success(request, f"“{reason.name}” was retired. Past closures are unchanged.")
        else:
            messages.success(request, f"“{reason.name}” was deleted.")
        return redirect("closure_reasons")
    return render(request, "main/closure_reason_remove.html", {"reason": reason, "used": reason.closures.exists()})


@never_cache
@require_POST
def restore_reason(request, pk):
    if denied := require_access(request, "change"):
        return denied
    reason = get_object_or_404(ClosureReason, pk=pk, retired=True)
    reason.retired = False
    reason.save(update_fields=["retired"])
    messages.success(request, f"“{reason.name}” is available again.")
    return redirect("closure_reasons")
