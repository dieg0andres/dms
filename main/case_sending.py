"""Review and record one sent date for complete certified mail envelopes."""

from django.core.signing import Signer
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .certified_mail import EASTERN
from .models import Case, CaseConflict, CaseHistory, CertifiedMail, actor_name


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
def mark_sent(selected, revision, include_shared, actor=None):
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

    count = sum(record_sending(envelope, review["today"], actor) for envelope in review["envelopes"])
    if count != review["total"]:
        raise CaseConflict("The envelope changed. Review the cases and try again.")
    return count, review["today"]


def record_sending(envelope, sent, actor, *, correction=False):
    """Both the individual editor and batch review hold SQLite's writer slot."""
    now = timezone.now()
    if not correction and envelope.sent_on:
        raise CaseConflict("This tracking number has already been mailed.")
    CertifiedMail.objects.filter(pk=envelope.pk).update(sent_on=sent)
    members = envelope.date_members if correction else envelope.members
    for member in members:
        changes = {"updated_at": now}
        if correction:
            # A later mailing is a separate cycle, with its own sent date.
            record, _ = member.deliveries.update_or_create(
                mailing=envelope, defaults={"tracking_number": str(envelope), "sent_date": sent},
            )
            if not member.deliveries.filter(pk__gt=record.pk).exists():
                changes["psd_sent_date"] = sent
        else:
            changes["psd_sent_date"] = sent
            if member.preparing_resend:
                changes.update(recommendation="", recommended_at=None, preparing_resend=False)
            member.deliveries.create(
                mailing=envelope, tracking_number=str(envelope), sent_date=sent,
                letter_id=member.saved_letter_id if member.saved_tracking == str(envelope) else None,
            )
        Case.update_active(member.pk, **changes)
        text = "Sent date corrected" if correction else "Replacement PSD sent" if member.preparing_resend else "PSD sent"
        member.history.create(
            action=CaseHistory.Action.SENT, occurred_at=now, actor=actor_name(actor),
            previous_stage=member.stage_label, comment=f"{text} · {sent:%b %d, %Y} · {envelope}",
        )
    return len(members)
