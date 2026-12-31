from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from .directory_filters import DIRECTORY_STATUSES, by_status, selected_status
from .models import Lawyer


class LawyerForm(forms.ModelForm):
    class Meta:
        model = Lawyer
        fields = ["firm", "name", "phone", "email"]
        widgets = {"phone": forms.TextInput(attrs={"type": "tel"})}


@never_cache
@require_safe
def lawyer_list(request):
    query = request.GET.get("q", "").strip()
    status = selected_status(request.GET)
    lawyers = by_status(Lawyer.objects.all(), status)
    if query:
        lawyers = lawyers.filter(
            Q(name__icontains=query) | Q(firm__icontains=query)
            | Q(phone__icontains=query) | Q(email__icontains=query)
        )
    page = Paginator(lawyers, 25).get_page(request.GET.get("page"))
    return render(request, "main/lawyer_list.html", {
        "page": page, "query": query, "status": status, "statuses": DIRECTORY_STATUSES,
        "show_table": bool(page or query or Lawyer.objects.exists()),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def lawyer_form(request, pk=None):
    lawyer = get_object_or_404(Lawyer, pk=pk) if pk is not None else None
    data = request.POST if request.method == "POST" else None
    form = LawyerForm(data, instance=lawyer, label_suffix="")
    if data is not None and form.is_valid():
        saved = form.save()
        action = "updated" if lawyer else "added"
        messages.success(request, f"{saved.name} was {action}.")
        return redirect("lawyer_list")
    return render(request, "main/lawyer_form.html", {"form": form, "lawyer": lawyer})


@never_cache
@require_http_methods(["GET", "POST"])
def lawyer_delete(request, pk):
    lawyer = get_object_or_404(Lawyer, pk=pk)
    if request.method == "POST":
        lawyer.delete()
        messages.success(request, f"{lawyer.name} was deleted.")
        return redirect("lawyer_list")
    return render(request, "main/lawyer_delete.html", {"lawyer": lawyer})
