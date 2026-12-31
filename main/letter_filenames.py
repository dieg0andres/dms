"""Case naming and PSD download names. Migration 0015 also uses the filename format."""

from datetime import date
from unicodedata import category, normalize


MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
NAME_PUNCTUATION = " -'’&"


def loss_stamp(loss):
    if isinstance(loss, str):
        loss = date.fromisoformat(loss)
    return f"{loss.day:02d}{MONTHS[loss.month - 1]}{loss.year % 100:02d}"


def _clean_name(value):
    # Keep accents, multi-word surnames and common punctuation in names.
    value = normalize("NFC", " ".join(value.split()))
    safe = "".join(
        char for char in value
        if char.isalnum() or char in NAME_PUNCTUATION or category(char) in {"Mn", "Mc"}
    )
    return " ".join(safe.split()).strip(NAME_PUNCTUATION)


def _fit(value, byte_limit):
    return value.encode("utf-8")[:byte_limit].decode("utf-8", errors="ignore").rstrip(NAME_PUNCTUATION)


def demand_letter_filename(case):
    if hasattr(case.provider, "short_name"):
        provider = _clean_name(case.provider.short_name) or "Provider"
    else:
        # Migration 0015 runs with historical providers, before short names exist.
        provider = _clean_name(case.provider.name).partition(" ")[0] or "Provider"
    surname = _clean_name(case.patient_last_name) or "Patient"
    stamp = loss_stamp(case.date_of_loss)

    # Keep the date and extension intact even on systems with a 255-byte limit.
    budget = 255 - len(f"PSD -  -  - {stamp}.docx")
    surname = _fit(surname, budget - min(len(provider.encode("utf-8")), budget // 2))
    provider = _fit(provider, budget - len(surname.encode("utf-8")))
    return f"PSD - {provider} - {surname} - {stamp}.docx"
