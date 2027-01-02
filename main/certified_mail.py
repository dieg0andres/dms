"""Certified mail inventory and case actions for the local SQLite application."""

import re
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Case, CaseConflict, CaseHistory, CertifiedMail, actor_name

FREE = Q(cases__isnull=True, sent_on__isnull=True, disposition="")
AVAILABLE = FREE & Q(lost_on__isnull=True)
LOST = FREE & Q(lost_on__isnull=False)
EASTERN = ZoneInfo("America/New_York")


def mailing_groups(cases):
    """Keep envelopes in first appearance order and checked letters in table order."""
    groups = {}
    for case in cases:
        groups.setdefault(case.mailing_id, []).append(case)
    for group in groups.values():
        envelope = group[0].mailing
        remaining = {member.pk: member for member in envelope.members}
        try:
            checked = [remaining.pop(case.pk) for case in group]
        except KeyError:
            raise CaseConflict("The envelope changed. Review the current cases and try again.") from None
        yield envelope, checked, list(remaining.values())


def add_numbers(text):
    # One label per line, including the printed spacing. Accept pasted columns
    # of complete numbers, but never splice two incomplete rows together.
    added = 0
    rejected = []
    seen = set()
    for line, row in enumerate(text.splitlines(), 1):
        for entry in re.split(r"[,;]|(?<=\d)\s+(?=[0-9]{22}(?:\s|$))", row):
            number = "".join(entry.split())
            if not number:
                continue
            if not re.fullmatch("[0-9]{22}", number):
                reason = "Enter exactly 22 digits."
            elif number in seen:
                reason = "Repeated in this batch."
            else:
                seen.add(number)
                # The unique constraint also covers simultaneous submissions.
                _, created = CertifiedMail.objects.get_or_create(number=number)
                if created:
                    added += 1
                    continue
                reason = "Already in inventory."
            rejected.append((line, entry.strip(), reason))
    return added, rejected


def available_labels():
    return CertifiedMail.objects.filter(AVAILABLE)


def change_label_status(pk, *, lost):
    # Check the expected state and absence of links in the same SQLite write.
    # Historical assignments can have a blank assigned_on date.
    labels = CertifiedMail.objects.filter(AVAILABLE if lost else LOST, pk=pk)
    if not labels.update(lost_on=timezone.localdate(timezone=EASTERN) if lost else None):
        raise CaseConflict("This label is no longer eligible. Check its current status and linked cases.")


def resolve_label(pk, decision):
    if decision not in ("available", "unavailable"):
        raise CaseConflict("Choose whether this label can be reused.")
    labels = CertifiedMail.objects.filter(
        pk=pk, disposition="pending", cases__isnull=True, sent_on=None, lost_on=None,
    )
    if not labels.update(disposition="" if decision == "available" else decision):
        raise CaseConflict("This label is no longer pending review.")


def restore_unavailable(pk):
    # Recheck the label in the same write, including mailings now linked only by history.
    labels = CertifiedMail.objects.filter(
        pk=pk, disposition="unavailable", assigned_on=None, sent_on=None, lost_on=None,
        cases__isnull=True, deliveries__isnull=True,
    )
    if not labels.update(disposition=""):
        raise CaseConflict("This label cannot be restored. Check its current status and linked cases.")


def pending_envelopes(insurer_id):
    labels = CertifiedMail.objects.filter(
        Q(cases__psd_sent_date__isnull=True) | Q(cases__preparing_resend=True),
        cases__insurance_company_id=insurer_id, cases__status=Case.Status.ACTIVE,
        sent_on=None, disposition="",
    ).distinct().prefetch_related("cases__provider", "cases__demand_letters")
    # Check every member, including any closed cases in historical data.
    return [label for label in labels if label.can_share_with(insurer_id)]


@transaction.atomic
def change_mailing(pk, action, insurer, revision, *, actor=None, decision="pending"):
    # Take SQLite's writer slot before inspecting inventory, target or siblings.
    Case.update_active(pk, status=Case.Status.ACTIVE)
    from .lifecycle import with_stages

    case = with_stages(Case.objects.with_envelopes()).get(pk=pk)
    resend = case.psd_sent_date and case.recommendation == Case.Recommendation.RESEND
    if str(case.insurance_company_id) != insurer or (case.psd_sent_date and not resend):
        raise CaseConflict("The insurer or sent date changed. Review this case before assigning a label.")
    if action == "unassign":
        if not case.mailing_id or case.mailing.revision != revision or case.mailing.sent_date:
            raise CaseConflict("The envelope changed. Review it before removing the case.")
        shared = len(case.mailing.members) > 1
        if case.preparing_resend:
            cancel_resend(case, decision, actor)
            return "Replacement removed. Remove its PSD from any prepared envelope."
        case._remove_from_mailing(decision)
        if shared:
            return "Removed this case from the shared envelope."
        return "Label returned to inventory." if decision == "available" else "Label unassigned. See Certified Mail."

    if case.mailing_id and (not resend or case.preparing_resend):
        raise CaseConflict("This case already has a tracking number.")
    if resend:
        if case.response_at:
            raise CaseConflict("A PSD response blocks this resend. Review the recommendation.")
        # Historical cases can predate certified mail inventory.
        remember_original(case)
    if action == "share":
        mailing = next((m for m in pending_envelopes(case.insurance_company_id) if m.revision == revision), None)
        if not mailing:
            raise CaseConflict("This envelope is no longer available to share. Review the case and try again.")
    elif action in ("assign", "new"):
        if action == "assign" and pending_envelopes(case.insurance_company_id):
            raise CaseConflict("An envelope is now available for this insurer. Select Assign tracking number again.")
        mailing = available_labels().first()
        if not mailing:
            raise CaseConflict("No labels available. Add tracking numbers in Certified mail.")
        mailing.assigned_on = timezone.localdate(timezone=EASTERN)
        mailing.save(update_fields=["assigned_on"])
    else:
        raise CaseConflict("Choose a tracking number action.")
    Case.update_active(pk, mailing=mailing, preparing_resend=bool(resend), updated_at=timezone.now())
    return f"Assigned {mailing}."


def remember_original(case):
    """Snapshot legacy or externally entered sent dates before changing tracking."""
    if case.mailing_id:
        CertifiedMail.objects.filter(pk=case.mailing_id).update(sent_on=case.psd_sent_date)
    if not case.deliveries.filter(mailing_id=case.mailing_id).exists():
        case.deliveries.create(
            mailing_id=case.mailing_id, sent_date=case.psd_sent_date,
            tracking_number=case.tracking_number or case.previous_tracking_number,
        )


def cancel_resend(case, decision, actor):
    """Inside the caller's write transaction, detach just this replacement."""
    if not case.preparing_resend or not case.mailing_id:
        raise CaseConflict("This replacement is no longer pending.")
    if decision not in ("available", "unavailable", "pending"):
        raise CaseConflict("Choose whether the unused tracking number can be reused.")
    prior = case.deliveries.first()
    if not prior or prior.mailing_id == case.mailing_id or case.mailing.sent_on:
        raise CaseConflict("Review the original mailing before canceling this replacement.")
    now = timezone.now()
    case.demand_letters.filter(
        tracking_number=case.tracking_number, canceled_at=None, generated_at__gte=case.recommended_at,
    ).update(canceled_at=now)
    Case.update_active(case.pk, mailing_id=prior.mailing_id, preparing_resend=False, updated_at=now)
    unused = CertifiedMail.objects.filter(pk=case.mailing_id, cases__isnull=True, sent_on=None)
    unused.update(assigned_on=None, disposition="" if decision == "available" else decision)
    case.history.create(
        action=CaseHistory.Action.CANCEL, occurred_at=now, actor=actor_name(actor),
        comment=f"Not sent · {case.tracking_number}",
    )
