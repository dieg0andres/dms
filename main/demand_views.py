from django.contrib import messages
from django.db import DatabaseError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from .case_views import require_access
from .demand_docx import FIELDS, TemplateError, fill_template
from .demand_files import letter_pdf
from .demand_pdf import PDFConversionError
from .demands import activate_template, delete_letter, generate_letter, read_document, sample_values, upload_template
from .lifecycle import with_stages
from .models import Case, CaseConflict, DemandLetter, DemandTemplate

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def download(data, filename, content_type=DOCX):
    response = HttpResponse(data, content_type=content_type)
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
        letter = generate_letter(
            pk, request.POST.get("version"), expected_revision=request.POST.get("generation_revision", ""),
        )
    except Case.DoesNotExist:
        raise Http404("This case is unavailable.") from None
    except (CaseConflict, TemplateError) as exc:
        messages.error(request, str(exc), extra_tags="demand")
    except OSError:
        messages.error(request, "Could not read the master or save the letter. No letter was created.",
                       extra_tags="demand")
    else:
        messages.success(request, f"Demand letter saved using version {letter.template_id}. "
                         "The PDF is prepared in the background. Nothing was sent.",
                         extra_tags="demand")
    return redirect(reverse("case_detail", args=[pk]) + "#pre-suit-demand")


def check_printable(letter):
    # Read both the cancellation and response status again for already-open tabs.
    case = with_stages(Case.objects.select_related("mailing")).filter(
        pk=letter.case_id, demand_letters__pk=letter.pk, demand_letters__canceled_at=None,
    ).first()
    if not case:
        raise CaseConflict("This letter was canceled or removed. Reload the case before printing.")
    if case.response_blocks_letter(letter):
        raise CaseConflict("A PSD response blocks this resend. Review the case before printing.")


@never_cache
@require_safe
def letter_file(request, pk, letter_id, pdf=False):
    if denied := require_access(request, "view"):
        return denied
    letter = get_object_or_404(DemandLetter, case_id=pk, pk=letter_id)
    # The print client asks for JSON errors. Ordinary archive downloads stay available.
    printing = pdf and request.get_preferred_type(["text/html", "application/json"]) == "application/json"
    try:
        if pdf:
            if printing:
                check_printable(letter)
            data = letter_pdf(letter)
            if printing:
                check_printable(letter)  # Conversion can take several seconds.
            return download(data, letter.pdf_filename, "application/pdf")
        return download(read_document(letter), letter.filename)
    except CaseConflict as exc:
        return JsonResponse({"error": str(exc)}, status=409)
    except (DemandLetter.DoesNotExist, OSError, TemplateError):
        raise Http404("This saved letter is unavailable.") from None
    except PDFConversionError as exc:
        # Print requests stay on the case page and show the error by the letter.
        if printing:
            return JsonResponse({"error": str(exc)}, status=503)
        messages.error(request, str(exc), extra_tags="demand")
        return redirect(reverse("case_detail", args=[pk]) + "#pre-suit-demand")


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def letter_delete(request, pk, letter_id):
    if denied := require_access(request, "change"):
        return denied
    letter = get_object_or_404(DemandLetter.objects.select_related("case__provider"), case_id=pk, pk=letter_id)
    back = reverse("case_detail", args=[pk]) + "#pre-suit-demand"
    if letter.case.is_closed:
        messages.error(request, "Reopen this case before deleting a letter.", extra_tags="demand")
        return redirect(back)
    if request.method != "POST":
        return render(request, "main/demand_letter_delete.html", {"letter": letter, "back": back})
    try:
        delete_letter(letter)
    except DemandLetter.DoesNotExist:
        raise Http404("This saved letter is unavailable.") from None
    except (CaseConflict, TemplateError) as exc:
        messages.error(request, str(exc), extra_tags="demand")
    except (OSError, DatabaseError):
        messages.error(request, "Could not delete the saved letter. Please try again.", extra_tags="demand")
    else:
        messages.success(request, "Saved letter deleted.", extra_tags="demand")
    return redirect(back)
