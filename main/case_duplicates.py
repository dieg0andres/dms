"""Review possible duplicates without changing a case or storing a draft."""

from unicodedata import normalize

from django.core.signing import Signer
from django.utils.crypto import constant_time_compare

from .models import Case


def patient_key(case):
    # SQLite's case-insensitive comparisons miss accented capital letters.
    return " ".join(normalize("NFC", case.patient_name).casefold().split())


def duplicate_review(draft, confirmation=""):
    candidates = Case.objects.filter(
        provider_id=draft.provider_id, date_of_loss=draft.date_of_loss,
    ).select_related("provider", "insurance_company", "mailing")
    name = patient_key(draft)
    matches = [case for case in candidates if patient_key(case) == name]
    if not matches:
        return None

    # Recheck the match set on Save. A new or changed case needs a fresh decision.
    state = (draft.provider_id, draft.date_of_loss, name, [(case.pk, case.updated_at) for case in matches])
    revision = Signer(salt="main.case_duplicates").signature(str(state))
    if constant_time_compare(confirmation, revision):
        return None
    return {"matches": matches, "revision": revision}
