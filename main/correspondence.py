"""Incoming correspondence and its repeatable case documents."""

from contextlib import ExitStack

from django import forms
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .forms import DocumentUploadField
from .models import REPLY, Case, CaseDocument, Correspondence, actor_name
from .payments import record_payment


class MultipleFileInput(forms.FileInput):
    allow_multiple_selected = True


class AttachmentsField(DocumentUploadField):
    def __init__(self):
        super().__init__(label="Attachments")
        self.widget = MultipleFileInput(attrs=self.widget.attrs)

    def clean(self, data, initial=None):
        uploads = []
        for upload in data or []:
            try:
                uploads.append(super().clean(upload))
            except forms.ValidationError as exc:
                raise forms.ValidationError(f"{upload.name} — {exc.messages[0]}") from exc
        return uploads


class AttachmentsForm(forms.Form):
    attachments = AttachmentsField()

    def clean(self):
        values = super().clean()
        if set(self.files) - {"attachments"}:
            raise forms.ValidationError("Choose files under Attachments.")
        return values


class CorrespondenceForm(AttachmentsForm):
    correspondence_date = forms.DateField(widget=forms.DateInput(attrs={"type": "date"}))
    payment_included = forms.TypedChoiceField(
        label="Did this correspondence include a payment for this case?",
        choices=[("yes", "Yes"), ("no", "No")], coerce=lambda choice: choice == "yes", widget=forms.RadioSelect,
    )
    sender = forms.ChoiceField(label="From", error_messages={"invalid_choice": "The sender changed. Reload the case."})
    other_sender = forms.CharField(label="Sender name", max_length=200, required=False)
    channel = forms.ChoiceField(
        label="Received via", choices=Correspondence.Channel.choices, initial=Correspondence.Channel.MAIL,
    )
    psd_response = forms.BooleanField(label="Response to the PSD", required=False)
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    document_description = forms.CharField(
        required=False, widget=forms.Textarea(attrs={"rows": 1, "placeholder": "Briefly describe the attached documents"}),
    )

    def __init__(self, case, *args, **kwargs):
        super().__init__(*args, label_suffix="", **kwargs)
        self.case = case
        # Include the assignment ID so a stale page can't silently log a different sender.
        insurer = f"insurer:{case.insurance_company_id}"
        self.fields["sender"].choices = [
            (insurer, f"Insurance company — {case.insurance_company.short_name}"),
            (f"provider:{case.provider_id}", f"Medical service provider — {case.provider.short_name}"),
            ("other", "Other"),
        ]
        self.fields["sender"].initial = insurer

    def clean(self):
        values = super().clean()
        sender = values.get("sender", "").partition(":")[0]
        values["sender"] = sender
        other = values.pop("other_sender", "")
        if sender == Correspondence.Sender.OTHER:
            if not other:
                self.add_error("other_sender", "Enter the sender’s name.")
            values["sender_name"] = other
        elif sender:
            party = self.case.insurance_company if sender == Correspondence.Sender.INSURER else self.case.provider
            values["sender_name"] = party.short_name
        if sender != Correspondence.Sender.INSURER:
            if values.get("payment_included"):
                self.add_error("payment_included", "Only insurer correspondence can include a payment.")
            if values.get("psd_response"):
                self.add_error("psd_response", "Only an insurer can respond to a PSD.")
        if values.get("psd_response") and not self.case.psd_sent_date and not values.get("payment_included"):
            self.add_error("psd_response", "A PSD response requires a sent date.")
        return values


def save_correspondence(case_id, entry_id, data, files, actor):
    # Check the current case and sender under the same write lock as the save.
    # Roll back newly stored files if any upload or the database commit fails.
    with ExitStack() as cleanup:
        with transaction.atomic(durable=True):
            Case.update_active(case_id, status=Case.Status.ACTIVE)
            if entry_id is None:
                case = Case.objects.select_related("insurance_company", "provider").get(pk=case_id)
                form = CorrespondenceForm(case, data, files)
            else:
                entry = get_object_or_404(Correspondence.for_case(case_id).select_related("case"), pk=entry_id)
                entry.check_open()
                case = entry.case
                form = AttachmentsForm(data, files)
            if not form.is_valid():
                raise forms.ValidationError([error for errors in form.errors.values() for error in errors])
            uploads = form.cleaned_data.pop("attachments")
            if entry_id is None:
                response = form.cleaned_data["psd_response"]
                form.cleaned_data["psd_response"] = bool(response and case.psd_sent_date)
                entry = case.correspondence.create(actor=actor_name(actor), **form.cleaned_data)
                if entry.payment_included:
                    record_payment(entry, data, actor, response=response)
                elif data.getlist("allocation_case"):
                    raise forms.ValidationError("Remove the payment amounts or select Yes.")
            elif not uploads:
                raise forms.ValidationError("Choose at least one attachment.")
            for upload in uploads:
                document = CaseDocument(case=case, kind=REPLY, correspondence=entry)
                document.store_upload(upload, cleanup)
            if entry_id is not None or not entry.payment_included:
                Case.update_active(case_id, updated_at=timezone.now())
        cleanup.pop_all()
    return entry
