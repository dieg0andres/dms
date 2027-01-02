"""Review and record one sent date for complete certified mail envelopes."""

from django.core.signing import Signer
from django.db import transaction
from django.db.models import Count
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .certified_mail import EASTERN, mailing_groups
from .models import Case, CaseConflict, CaseHistory, CertifiedMail, DemandLetter, actor_name


def review_sending(selected):
    by_id = Case.objects.with_envelopes().in_bulk(selected)
    if not by_id or len(by_id) != len(selected):
        raise CaseConflict("The selection changed. Review the current cases and try again.")
    cases = [by_id[pk] for pk in selected]
    for case in cases:
        if reason := case.sent_blocker():
            raise CaseConflict(reason)

    today = timezone.localdate(timezone=EASTERN)
    envelopes = [(envelope, checked + additional) for envelope, checked, additional in mailing_groups(cases)]
    members = [member for _, group in envelopes for member in group]
    # Bind confirmation to the day, checked rows, envelope membership and saved letters.
    state = [(m.pk, m.mailing_id, m.updated_at, m.saved_letter_id) for m in members]
    revision = Signer(salt="main.mark_sent").signature(str((today, sorted(selected), state)))
    return {
        "today": today, "envelopes": envelopes, "revision": revision,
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

    count = sum(record_sending(envelope, review["today"], actor) for envelope, _ in review["envelopes"])
    if count != review["total"]:
        raise CaseConflict("The envelope changed. Review the cases and try again.")
    return count, review["today"]


def record_sending(envelope, sent, actor, *, correction=False):
    """Both the individual editor and batch review hold SQLite's writer slot."""
    now = timezone.now()
    if not correction and envelope.sent_on:
        raise CaseConflict("This tracking number has already been mailed.")
    # A former member may now show a later resend as its current PSD date.
    if correction:
        comment = CaseHistory.date_correction_comment(envelope.sent_date, sent, str(envelope))
    CertifiedMail.objects.filter(pk=envelope.pk).update(sent_on=sent)
    members = envelope.date_members if correction else envelope.members
    if not correction:
        # A user can print any saved version. Like historical migration 0027,
        # link a letter only when the label identifies one uncanceled copy.
        matching = DemandLetter.objects.filter(
            case_id__in=[member.pk for member in members], tracking_number=str(envelope), canceled_at=None,
        ).exclude(file="")
        counts = matching.values("case_id").annotate(copies=Count("pk"))
        ambiguous = set(counts.filter(copies__gt=1).values_list("case_id", flat=True))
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
            text = "Replacement PSD sent" if member.preparing_resend else "PSD sent"
            comment = f"{text} · {sent:%b %d, %Y} · {envelope}"
            changes["psd_sent_date"] = sent
            if member.preparing_resend:
                changes.update(recommendation="", recommended_at=None, preparing_resend=False)
            identified = member.saved_tracking == str(envelope) and member.pk not in ambiguous
            member.deliveries.create(
                mailing=envelope, tracking_number=str(envelope), sent_date=sent,
                letter_id=member.saved_letter_id if identified else None,
            )
        Case.update_active(member.pk, **changes)
        member.history.create(
            action=CaseHistory.Action.SENT, occurred_at=now, actor=actor_name(actor),
            previous_stage=member.stage_label, comment=comment,
        )
    return len(members)
