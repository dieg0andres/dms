"""Verified letter storage and background PDF preparation."""

import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from hashlib import sha256

from django.core.files import locks
from django.core.files.base import ContentFile
from django.db import DatabaseError, connections, transaction

from .demand_docx import TemplateError
from .demand_pdf import PDFConversionError, convert_to_pdf
from .models import DemandLetter

logger = logging.getLogger(__name__)
# Starts lazily on first submit. Limit background LibreOffice use per web process.
_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dms-pdf")


def _verified_bytes(source, size, digest):
    data = source.read(size + 1)
    if len(data) != size or sha256(data).hexdigest() != digest:
        raise TemplateError("The saved file has changed. Restore it from a verified backup.")
    return data


def read_document(record, *, pdf=False):
    if pdf:
        with record.pdf_file.open("rb") as source:
            return _verified_bytes(source, record.pdf_size, record.pdf_sha256)
    with record.file.open("rb") as source:
        return _verified_bytes(source, record.size, record.sha256)


def store_document(record, data):
    """Insert before writing so the paired SQLite/file backup cannot split a save."""
    record.size = len(data)
    record.sha256 = sha256(data).hexdigest()
    try:
        with transaction.atomic():
            record.save(force_insert=True)
            record.file.save("document.docx", ContentFile(data), save=False)
            record.save(update_fields=["file"])
    except Exception:
        if record.file:
            record.file.delete(save=False)
        raise
    return record


def _save_pdf(letter, data):
    # Only hold the SQLite writer slot for publication, never for conversion.
    # The conditional update also prevents a late job resurrecting a deleted letter.
    letter.pdf_size = len(data)
    letter.pdf_sha256 = sha256(data).hexdigest()
    with ExitStack() as rollback:
        with transaction.atomic(durable=True):
            target = DemandLetter.objects.filter(pk=letter.pk, file=letter.file.name, pdf_file="")
            if not target.update(pdf_size=letter.pdf_size, pdf_sha256=letter.pdf_sha256):
                raise DemandLetter.DoesNotExist
            letter.pdf_file.save("letter.pdf", ContentFile(data), save=False)
            rollback.callback(letter.pdf_file.storage.delete, letter.pdf_file.name)
            target.update(pdf_file=letter.pdf_file.name)
        rollback.pop_all()


def letter_pdf(letter):
    """Return the saved PDF, preparing it once for older or interrupted letters."""
    if letter.pdf_file:
        return read_document(letter, pdf=True)

    # Concurrent requests and background jobs can come from different Gunicorn
    # processes. Lock the unique source file, then check if another job finished.
    with letter.file.open("rb") as source:
        if not locks.lock(source, locks.LOCK_EX):
            raise PDFConversionError("The PDF is being prepared. Please try again.")
        current = DemandLetter.objects.get(pk=letter.pk, case_id=letter.case_id, file=letter.file.name)
        if not current.pdf_file:
            word = _verified_bytes(source, current.size, current.sha256)
            pdf = convert_to_pdf(word)
            try:
                _save_pdf(current, pdf)
            except (OSError, DatabaseError):
                raise PDFConversionError("Could not save the PDF. Try again or download Word.") from None
        return read_document(current, pdf=True)


def _prepare_pdf(letter_id, word_name):
    try:
        letter = DemandLetter.objects.get(pk=letter_id, file=word_name)
        if not letter.pdf_file:
            letter_pdf(letter)
    except DemandLetter.DoesNotExist:
        pass  # Deleted before or during conversion.
    except (OSError, DatabaseError, TemplateError, PDFConversionError):
        logger.warning("Could not prepare the PDF for letter %s. A PDF request will retry.", letter_id)
    except Exception:
        logger.exception("Unexpected PDF preparation failure for letter %s.", letter_id)
    finally:
        connections.close_all()


def schedule_pdf(letter):
    # No file or database connection crosses threads. The committed Word file
    # remains available even if the worker or LibreOffice cannot start.
    letter_id, word_name = letter.pk, letter.file.name
    transaction.on_commit(lambda: _worker.submit(_prepare_pdf, letter_id, word_name), robust=True)
