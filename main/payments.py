"""Distribute a receipt once and keep prior versions for review."""

from decimal import Decimal

from django import forms
from django.db import transaction
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .models import Case, CaseConflict, CaseDocument, Correspondence, PaymentAllocation, PaymentRevision, actor_name
from .certified_mail import EASTERN

COMPONENTS = ("benefits", "interest", "penalty", "postage")
ZERO = Decimal("0.00")


class PaymentForm(forms.Form):
    method = forms.ChoiceField(
        choices=[("", "—"), *PaymentRevision.Method.choices], initial=PaymentRevision.Method.CHECK,
        label="Payment method", required=False,
    )
    reference = forms.CharField(
        label="Check number(s) / reference", required=False,
        widget=forms.Textarea(attrs={"rows": 2, "placeholder": "One per line, with optional notes"}),
    )
    payment_total = forms.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal(".01"), required=False)


def case_info(case, credit=ZERO, *, search=False):
    info = {
        "id": case.pk, "number": case.case_number, "patient": case.patient_last_name,
        "sent": bool(case.psd_sent_date), "state": case.updated_at.isoformat(),
        # When correcting, show the balance without the credit being replaced.
        "balance": str(max(ZERO, case.balance_before_payments - case.benefits_received + credit)),
    }
    if search:
        info.update(patient=case.patient_name, provider=case.provider.short_name,
                    insurer=case.insurance_company.short_name, claim=case.claim_number)
    return info


def rows_from_post(data, owner_id):
    ids = data.getlist("allocation_case")
    columns = {name: data.getlist(name) for name in COMPONENTS}
    if not ids or any(len(column) != len(ids) for column in columns.values()):
        raise forms.ValidationError("Enter the payment amounts for each case.")
    money = forms.DecimalField(required=False, min_value=ZERO, max_digits=12, decimal_places=2)
    key = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    rows = {}
    for index, value in enumerate(ids):
        case_id = key.clean(value)
        if case_id in rows:
            raise forms.ValidationError("Include each case only once.")
        try:
            amounts = {name: money.clean(values[index]) or ZERO for name, values in columns.items()}
        except forms.ValidationError as exc:
            raise forms.ValidationError("Use nonnegative dollar amounts with up to two decimal places.") from exc
        if not any(amounts.values()):
            raise forms.ValidationError("Allocate a positive amount to every selected case.")
        rows[case_id] = amounts
    if owner_id not in rows:
        raise forms.ValidationError("Keep the original case in the distribution.")
    return rows


def record_payment(entry, data, actor, *, previous=None, response=False):
    """Called only inside a transaction after claiming the case's SQLite write lock."""
    form = PaymentForm(data)
    if not form.is_valid():
        raise forms.ValidationError("Check the payment method and total payment amount.")
    rows = rows_from_post(data, entry.case_id)
    total = sum(sum(amounts.values()) for amounts in rows.values())
    entered = form.cleaned_data.pop("payment_total")
    if len(rows) > 1 and entered != total:
        raise forms.ValidationError("The total payment must equal the total allocated across all cases.")
    if total >= Decimal("1000000000000"):
        raise forms.ValidationError("The total payment is too large.")
    cases = Case.objects.filter(pk__in=rows, status=Case.Status.ACTIVE).in_bulk()
    if len(cases) != len(rows):
        raise CaseConflict("A selected case is closed or no longer available. Review the distribution.")
    if data.getlist("allocation_state") != [cases[pk].updated_at.isoformat() for pk in rows]:
        raise CaseConflict("A case changed or this payment was already saved. Reload and check the balances.")
    if response and not any(case.psd_sent_date for case in cases.values()):
        raise forms.ValidationError("A PSD response requires a sent date.")

    # A financial correction must not turn general mail into a response if
    # a case's demand was sent after the original correspondence.
    prior = {}
    if previous:
        prior = dict(PaymentAllocation.objects.filter(revision__entry=entry).order_by("pk").values_list(
            "case_id", "psd_response",
        ))
        # A previously removed case may since have started a new demand cycle.
        received = timezone.localdate(entry.received_at, timezone=EASTERN)
        for case_id in rows.keys() - set(previous.allocations.values_list("case_id", flat=True)):
            if cases[case_id].psd_sent_date and cases[case_id].psd_sent_date > received:
                prior[case_id] = False
        response = any(prior.values())
        previous.current = False
        previous.save(update_fields=["current"])
    payment = entry.payments.create(total=total, actor=actor_name(actor), **form.cleaned_data)
    for pk, amounts in rows.items():
        sent = cases[pk].psd_sent_date
        eligible = sent and (not previous or sent <= timezone.localdate(entry.received_at, timezone=EASTERN))
        payment.allocations.create(
            case=cases[pk], psd_response=prior.get(pk, bool(response and eligible)), **amounts,
        )
    affected = set(rows)
    if previous:
        affected.update(previous.allocations.values_list("case_id", flat=True))
    Case.objects.filter(pk__in=affected).update(updated_at=timezone.now())


@transaction.atomic(durable=True)
def change_payment(case_id, entry_id, data, actor):
    Case.update_active(case_id, status=Case.Status.ACTIVE)
    entry = get_object_or_404(Correspondence.for_case(case_id), pk=entry_id, payment_included=True)
    entry.check_open()
    previous = entry.payments.filter(current=True).first()
    if data.get("revision") != str(previous.pk if previous else 0) or (previous and previous.void_reason):
        raise CaseConflict("This payment changed. Reload the case before trying again.")
    if data.get("action") == "correct":
        record_payment(entry, data, actor, previous=previous, response=entry.psd_response)
    elif data.get("action") == "void" and previous:
        reason = data.get("void_reason", "").strip()
        if not reason:
            raise forms.ValidationError("Enter a reason for voiding the payment.")
        previous.current = False
        previous.save(update_fields=["current"])
        voided = entry.payments.create(
            actor=actor_name(actor), void_reason=reason, total=previous.total,
            method=previous.method, reference=previous.reference,
        )
        # Keep the correspondence and its files visible in all affected cases.
        for row in previous.allocations.all():
            voided.allocations.create(
                case_id=row.case_id, psd_response=row.psd_response,
                **{field: getattr(row, field) for field in COMPONENTS},
            )
        Case.objects.filter(allocations__revision=voided).update(updated_at=timezone.now())
    else:
        raise forms.ValidationError("Choose a valid payment action.")
    return entry


def payment_context(case):
    cases = Case.objects.with_benefits().select_related("provider", "insurance_company")
    allocations = PaymentAllocation.objects.order_by("pk").prefetch_related(Prefetch("case", queryset=cases))
    revisions = PaymentRevision.objects.prefetch_related(Prefetch("allocations", queryset=allocations))
    entries = list(Correspondence.for_case(case.pk).prefetch_related(
        Prefetch("attachments", queryset=CaseDocument.objects.order_by("pk")),
        Prefetch("payments", queryset=revisions),
    ))
    totals = {key: ZERO for key in COMPONENTS}
    for entry in entries:
        versions = list(entry.payments.all())
        entry.payment = next((v for v in versions if v.current), None)
        insurer = entry.sender == Correspondence.Sender.INSURER
        entry.response_here = insurer and entry.psd_response
        can_designate = (insurer and case.psd_sent_date and
                         timezone.localdate(entry.received_at, timezone=EASTERN) >= case.psd_sent_date)
        entry.response_editable = entry.response_here or can_designate
        entry.can_change = not case.is_closed
        if not entry.payment_included:
            continue
        payment = entry.payment
        rows = list(payment.allocations.all()) if payment else []
        entry.can_change = entry.can_change and not any(a.case.is_closed for a in rows)
        if rows:
            part = next(a for a in rows if a.case_id == case.pk)
            entry.credit = part
            entry.response_here = insurer and part.psd_response
            entry.response_editable = entry.response_here or can_designate
            if not payment.void_reason:
                for key in COMPONENTS:
                    totals[key] += getattr(part, key)
        entry.editor_id = f"payment-{entry.pk}"
        entry.editor = {
            "revision": payment.pk if payment else 0, "owner": entry.case_id,
            "method": payment.method if payment else "check", "reference": payment.reference if payment else "",
            "total": str(payment.total) if payment else "",
            "rows": [
                {**case_info(row.case, row.benefits), **{k: str(getattr(row, k)) for k in COMPONENTS}}
                for row in rows
            ] or [case_info(case)],
        }
    totals["total"] = sum(totals.values())
    return {
        "entries": entries, "receipts": totals, "payment_form": PaymentForm(label_suffix=""),
        "payment_case": case_info(case),
        "replies": [doc for entry in entries for doc in entry.attachments.all()],
    }
