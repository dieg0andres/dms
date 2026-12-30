from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .case_views import require_access
from .demand_docx import FIELDS, TemplateError, fill_template
from .demands import activate_template, generate_letter, read_document, sample_values, upload_template
from .models import Case, DemandLetter, DemandTemplate

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def download(data, filename):
    response = HttpResponse(data, content_type=DOCX)
    response["Content-Disposition"] = content_disposition_header(True, filename)
    return response


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def document_templates(request):
    error = None
    if request.method == "POST":
        try:
            if len(request.FILES.getlist("template")) != 1:
                raise TemplateError("Choose a Word document to upload.")
            version = upload_template(request.FILES["template"])
        except TemplateError as exc:
            error = str(exc)
        except OSError:
            error = "Could not save the upload. The active template is unchanged."
        else:
            messages.success(request, f"Version {version.pk} passed validation. Review the sample before activating it.")
            return redirect("document_templates")
    versions = list(DemandTemplate.objects.all())
    return render(request, "main/document_templates.html", {
        "active": next((v for v in versions if v.active), None),
        "versions": [v for v in versions if not v.active],
        "fields": FIELDS, "error": error,
    })


@never_cache
@require_safe
def template_file(request, pk, sample=False):
    version = get_object_or_404(DemandTemplate, pk=pk)
    try:
        data = read_document(version)
        if sample:
            data = fill_template(data, sample_values())
    except OSError:
        raise Http404("This template is unavailable.") from None
    except TemplateError as exc:
        messages.error(request, str(exc))
        return redirect("document_templates")
    prefix = "SAMPLE" if sample else "PSD-master"
    return download(data, f"{prefix}-v{pk}.docx")


@never_cache
@require_POST
def activate(request, pk):
    version = get_object_or_404(DemandTemplate, pk=pk)
    try:
        activate_template(version)
    except TemplateError as exc:
        messages.error(request, str(exc))
    except OSError:
        messages.error(request, "This file is unavailable. The active template is unchanged.")
    else:
        messages.success(request, f"Version {pk} is active for new letters. Saved letters are unchanged.")
    return redirect("document_templates")


@never_cache
@require_POST
def generate(request, pk):
    if denied := require_access(request, "change"):
        return denied
    try:
        letter = generate_letter(pk, request.POST.get("version"), request.POST.getlist("names"))
    except Case.DoesNotExist:
        raise Http404("This case is unavailable.") from None
    except TemplateError as exc:
        messages.error(request, str(exc), extra_tags="demand")
    except OSError:
        messages.error(request, "Could not read the master or save the letter. No letter was created.",
                       extra_tags="demand")
    else:
        messages.success(request, f"Letter #{letter.pk} saved using version {letter.template_id}. Nothing was sent.",
                         extra_tags="demand")
    return redirect(reverse("case_detail", args=[pk]) + "#pre-suit-demand")


@never_cache
@require_safe
def letter_file(request, pk, letter_id):
    if denied := require_access(request, "view"):
        return denied
    letter = get_object_or_404(DemandLetter.objects.select_related("case"), case_id=pk, pk=letter_id)
    try:
        return download(read_document(letter), letter.filename)
    except (OSError, TemplateError):
        raise Http404("This saved letter is unavailable.") from None
