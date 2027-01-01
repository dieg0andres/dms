"""Review and record one sent date for complete certified mail envelopes."""

from django.core.signing import Signer
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .certified_mail import EASTERN
from .models import Case, CaseConflict


def review_sending(selected):
    cases = list(Case.objects.filter(pk__in=selected).with_envelopes())
    if not cases or len(cases) != len(selected):
        raise CaseConflict("The selection changed. Review the current cases and try again.")
    envelopes = {}
    for case in cases:
        if reason := case.sent_blocker():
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
