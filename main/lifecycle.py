"""One definition of stage for case details, worklists and action eligibility."""
from datetime import timedelta

from django.core.signing import Signer
from django.db import models, transaction
from django.db.models import F, OuterRef, Q, Subquery, Value, When
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from .certified_mail import EASTERN
from .models import Case, CaseConflict, CaseHistory, Correspondence, PaymentAllocation, actor_name


class Stage(models.TextChoices):
    PRE = "pre", "Pre-PSD"
    WAITING = "waiting", "Awaiting response"
    DUE = "due", "Follow-up due"
    RECEIVED = "received", "Response received"
    SUIT = "suit", "Potential suit"
    CLOSURE = "closure", "Potential closure"
    RESEND = "resend", "Resend PSD"


def with_stages(cases):
    # Part 2 shared receipts retain the designation for each participating case.
    # Voiding changes the money, not the fact that a reply was received.
    # Separate index lookups avoid scanning all insurer mail for every case.
    insurer = Correspondence.objects.filter(sender=Correspondence.Sender.INSURER).order_by()
    own = insurer.filter(case_id=OuterRef("pk"), psd_response=True).values("received_at")
    shared = insurer.filter(
        payments__current=True, payments__allocations__case_id=OuterRef("pk"),
        payments__allocations__psd_response=True,
    ).values("received_at")
    responses = own.union(shared, all=True).order_by("received_at")
    cutoff = timezone.localdate(timezone=EASTERN) - timedelta(days=35)
    return cases.annotate(response_at=Subquery(responses[:1])).annotate(
        stage=models.Case(
            When(status=Case.Status.CLOSED, then=Value("")),
            When(~Q(recommendation=""), then=F("recommendation")),
            When(psd_sent_date__isnull=True, then=Value(Stage.PRE)),
            When(response_at__isnull=False, then=Value(Stage.RECEIVED)),
            When(psd_sent_date__lte=cutoff, then=Value(Stage.DUE)),
            default=Value(Stage.WAITING), output_field=models.CharField(),
        )
    )


def blocker(case, action):
    if case.is_closed:
        return "Case closed"
    if action == "remove":
        return "" if case.recommendation else "No recommendation to remove"
    if case.recommendation == action:
        return "Already marked for " + case.get_recommendation_display()
    if action in (Stage.SUIT, Stage.RESEND) and not case.psd_sent_date:
        return "PSD never sent"
    if action == Stage.RESEND and case.response_at:
        return "PSD response already received"
    return ""


def review_recommendations(selected, action):
    if action not in (*Case.Recommendation.values, "remove") or not selected:
        raise CaseConflict("Choose cases and a recommendation.")
    cases = list(with_stages(Case.objects.filter(pk__in=selected).select_related("provider")).order_by("pk"))
    if len(cases) != len(selected):
        raise CaseConflict("The selection changed. Review the current cases and try again.")
    eligible, excluded, state = [], [], []
    for case in cases:
        reason = blocker(case, action)
        if reason:
            excluded.append((case, reason))
        else:
            eligible.append(case)
        state.append((case.pk, case.updated_at, case.stage, case.response_at, reason))
    canceled = [case for case in eligible if case.preparing_resend]
    labels = []
    if canceled:
        from .models import CertifiedMail

        leaving = {case.pk for case in canceled}
        envelopes = CertifiedMail.objects.filter(pk__in={c.mailing_id for c in canceled}).prefetch_related(
            "cases__demand_letters",
        )
        for label in envelopes:
            state.append(label.revision)
            if all(member.pk in leaving for member in label.members):
                labels.append(label)
    revision = Signer(salt="main.recommendations").signature(str((action, state)))
    return dict(revision=revision, eligible=eligible, excluded=excluded, labels=labels, canceled=canceled)


@transaction.atomic
def apply_recommendations(selected, action, revision, actor, decisions):
    # Take SQLite's writer lock before rebuilding the review. A stale confirmation
    # cannot overwrite a newer recommendation or remove a newly arrived response.
    Case.objects.filter(pk__in=selected).update(status=F("status"))
    review = review_recommendations(selected, action)
    if not constant_time_compare(review["revision"], revision):
        raise CaseConflict("The selection changed. Review the current cases and try again.")
    if decisions.keys() - {label.pk for label in review["labels"]}:
        raise CaseConflict("The envelope changed. Review the unused labels.")
    if review["canceled"]:
        from .certified_mail import cancel_resend

        for case in review["canceled"]:
            cancel_resend(case, decisions.get(case.mailing_id, "pending"), actor)
    now = timezone.now()
    new = "" if action == "remove" else action
    for case in review["eligible"]:
        Case.update_active(case.pk, recommendation=new, recommended_at=now if new else None, updated_at=now)
        case.history.create(
            action=CaseHistory.Action.RECOMMEND, actor=actor_name(actor), occurred_at=now,
            previous_stage=case.stage_label,
            comment=Stage(new).label if new else "Recommendation removed",
        )
    return len(review["eligible"])


@transaction.atomic
def correct_response(pk, entry_id, value, state, actor):
    Case.update_active(pk, status=Case.Status.ACTIVE)
    case = Case.objects.get(pk=pk)
    if state != case.updated_at.isoformat() or value not in ("yes", "no"):
        raise CaseConflict("The case changed. Review the correspondence and try again.")
    entry = Correspondence.for_case(pk).filter(pk=entry_id, sender=Correspondence.Sender.INSURER).first()
    if not entry or not case.psd_sent_date:
        raise CaseConflict("Only insurer correspondence for a sent PSD can be marked as a response.")
    part = PaymentAllocation.objects.filter(revision__entry=entry, revision__current=True, case_id=pk).first()
    old = part.psd_response if part else entry.psd_response
    new = value == "yes"
    received = timezone.localdate(entry.received_at, timezone=EASTERN)
    if new and received < case.psd_sent_date:
        raise CaseConflict("This correspondence predates the current PSD.")
    if new == old:
        return
    if part:
        part.psd_response = new
        part.save(update_fields=["psd_response"])
    if pk == entry.case_id:
        entry.psd_response = new
        entry.save(update_fields=["psd_response"])
    now = timezone.now()
    Case.update_active(pk, updated_at=now)
    change = "General correspondence → PSD response" if new else "PSD response → General correspondence"
    case.history.create(
        action=CaseHistory.Action.RESPONSE, occurred_at=now, actor=actor_name(actor),
        comment=f"Correspondence #{entry.pk} · {received:%b %d, %Y} · {change}",
    )
