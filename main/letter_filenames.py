"""Download names for saved demands. Migration 0015 also uses this format."""

from datetime import date
from unicodedata import category, normalize


MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()
NAME_PUNCTUATION = " -'’&"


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
    provider = _clean_name(case.provider.name).split()
    first_word = provider[0] if provider else "Provider"
    surname = _clean_name(case.patient_last_name) or "Patient"
    loss = case.date_of_loss
    if isinstance(loss, str):
        loss = date.fromisoformat(loss)
    stamp = f"{loss.day:02d}{MONTHS[loss.month - 1]}{loss.year % 100:02d}"

    # Keep the date and extension intact even on systems with a 255-byte limit.
    budget = 255 - len(f"PSD -  -  - {stamp}.docx")
    surname = _fit(surname, budget - min(len(first_word.encode("utf-8")), budget // 2))
    first_word = _fit(first_word, budget - len(surname.encode("utf-8")))
    return f"PSD - {first_word} - {surname} - {stamp}.docx"
