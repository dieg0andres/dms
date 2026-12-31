"""Review and record one sent date for complete certified mail envelopes."""

from django.core.signing import Signer
from django.db import transaction
from django.db.models import OuterRef, Prefetch, Subquery
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .certified_mail import EASTERN
from .models import Case, CaseConflict, DemandLetter


def with_envelopes(cases):
    # Include members hidden by filters or pagination. A date alone is not a saved letter.
    letters = DemandLetter.objects.filter(case_id=OuterRef("pk")).exclude(file="").order_by("-generated_at", "-pk")
    members = Case.objects.select_related("provider").annotate(
        saved_letter_id=Subquery(letters.values("pk")[:1]),
        saved_tracking=Subquery(letters.values("tracking_number")[:1]),
    )
    return cases.select_related("mailing").prefetch_related(Prefetch("mailing__cases", queryset=members))


def sent_blocker(case):
    if case.is_closed:
        return "This case is closed."
    if case.psd_sent_date:
        return "The PSD is already marked as sent."
    if not case.mailing_id:
        return "Assign a certified mail tracking number first."
    for member in case.mailing.members:
        if member.is_closed or member.psd_sent_date:
            return "Every case in the envelope must be active and unsent."
        if not member.saved_letter_id:
            if member.pk == case.pk:
                return "Save a pre-suit demand letter first."
            return "Another case in this envelope needs a saved letter."
    return ""


def review_sending(selected):
    cases = list(with_envelopes(Case.objects.filter(pk__in=selected)))
    if not cases or len(cases) != len(selected):
        raise CaseConflict("The selection changed. Review the current cases and try again.")
    envelopes = {}
    for case in cases:
        if reason := sent_blocker(case):
            raise CaseConflict(reason)
        envelopes[case.mailing_id] = case.mailing

    today = timezone.localdate(timezone=EASTERN)
    members = [member for envelope in envelopes.values() for member in envelope.members]
    if not selected.issubset({m.pk for m in members}):
        raise CaseConflict("The envelope changed. Review the current cases and try again.")
    # Bind confirmation to the day, checked rows, envelope membership and saved letters.
    state = [(m.pk, m.mailing_id, m.updated_at, m.saved_letter_id) for m in members]
    revision = Signer(salt="main.mark_sent").signature(str((today, sorted(selected), state)))
    return {
        "today": today, "envelopes": list(envelopes.values()), "revision": revision,
        "total": len(members), "additional": len(members) - len(selected),
    }


@transaction.atomic
def mark_sent(selected, revision, include_shared):
    # Acquire the SQLite writer slot before rechecking the entire batch.
    try:
        Case.update_active(min(selected), status=Case.Status.ACTIVE)
    except Case.DoesNotExist:
        raise CaseConflict("A selected case is no longer available.") from None
    review = review_sending(selected)
    if not constant_time_compare(review["revision"], revision):
        raise CaseConflict("The date or selection changed. Review the cases and try again.")
    if review["additional"] and not include_shared:
        raise CaseConflict("Confirm all cases in the shared envelope before saving.")

    # Every linked case is active, unsent and included in the confirmation.
    count = Case.objects.filter(mailing__in=review["envelopes"]).update(
        psd_sent_date=review["today"], updated_at=timezone.now(),
    )
    if count != review["total"]:
        raise CaseConflict("The envelope changed. Review the cases and try again.")
    return count, review["today"]
