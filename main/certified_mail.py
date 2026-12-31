"""Certified mail inventory and case actions for the local SQLite application."""

import re
from zoneinfo import ZoneInfo

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .models import Case, CaseConflict, CertifiedMail

AVAILABLE = Q(cases__isnull=True, lost_on__isnull=True)
LOST = Q(cases__isnull=True, lost_on__isnull=False)
EASTERN = ZoneInfo("America/New_York")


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


def pending_envelopes(insurer_id):
    labels = CertifiedMail.objects.filter(
        cases__insurance_company_id=insurer_id, cases__status=Case.Status.ACTIVE,
        cases__psd_sent_date__isnull=True,
    ).distinct().prefetch_related("cases__provider")
    # Check every member, including any closed cases in historical data.
    return [label for label in labels if label.can_share_with(insurer_id)]


@transaction.atomic
def change_mailing(pk, action, insurer, revision):
    # Take SQLite's writer slot before inspecting inventory, target or siblings.
    Case.update_active(pk, status=Case.Status.ACTIVE)
    case = Case.objects.select_related("mailing").prefetch_related("mailing__cases").get(pk=pk)
    if str(case.insurance_company_id) != insurer or case.psd_sent_date:
        raise CaseConflict("The insurer or sent date changed. Review this case before assigning a label.")
    if action == "unassign":
        if not case.mailing_id or case.mailing.revision != revision or case.mailing.sent_date:
            raise CaseConflict("The envelope changed. Review it before removing the case.")
        shared = len(case.mailing.members) > 1
        case._remove_from_mailing()
        return "Removed this case from the shared envelope." if shared else "Label returned to inventory."

    if case.mailing_id:
        raise CaseConflict("This case already has a tracking number.")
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
    Case.update_active(pk, mailing=mailing, updated_at=timezone.now())
    return f"Assigned {mailing}."
