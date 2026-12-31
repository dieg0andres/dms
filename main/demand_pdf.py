"""Render a saved Word letter locally, without modifying the archive."""

import os
import shutil
import signal
import subprocess
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

from django.conf import settings


class PDFConversionError(Exception):
    pass


def libreoffice_path():
    if settings.DMS_SOFFICE:
        return shutil.which(settings.DMS_SOFFICE)
    return (
        shutil.which("soffice") or shutil.which("libreoffice")
        or shutil.which("/Applications/LibreOffice.app/Contents/MacOS/soffice")
    )


def _environment(folder):
    # Keep temporary files private and avoid passing Django settings to Writer.
    env = {
        "HOME": str(folder), "TMPDIR": str(folder), "PATH": os.environ.get("PATH", os.defpath),
        "LANG": os.environ.get("LANG", "C.UTF-8"),
    }
    if "FONTCONFIG_FILE" in os.environ:
        env["FONTCONFIG_FILE"] = os.environ["FONTCONFIG_FILE"]
    elif sys.platform == "darwin":
        # Headless Mac builds may otherwise see only their bundled fonts.
        for path in ("/opt/homebrew/etc/fonts/fonts.conf", "/usr/local/etc/fonts/fonts.conf"):
            if Path(path).is_file():
                env["FONTCONFIG_FILE"] = path
                break
    return env


def _render(executable, folder):
    # A separate profile per job prevents concurrent conversions from sharing
    # a process or handing the document to an open desktop session.
    args = [
        executable, f"-env:UserInstallation={(folder / 'profile').as_uri()}",
        "--headless", "--nologo", "--norestore", "--convert-to", "pdf:writer_pdf_Export",
        "--outdir", str(folder), str(folder / "letter.docx"),
    ]
    with subprocess.Popen(
        args, cwd=folder, env=_environment(folder), start_new_session=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as writer:
        try:
            return writer.wait(timeout=20)
        except subprocess.TimeoutExpired:
            # Some installations launch Writer through a separate wrapper process.
            with suppress(ProcessLookupError):
                os.killpg(writer.pid, signal.SIGKILL)
            raise PDFConversionError("PDF creation timed out. Try again or download Word.") from None


def convert_to_pdf(docx):
    executable = libreoffice_path()
    if not executable:
        raise PDFConversionError("Printing and PDF downloads need LibreOffice on the DMS server. You can still download Word.")
    try:
        with TemporaryDirectory(prefix="dms-pdf-") as directory:
            folder = Path(directory).resolve()
            (folder / "letter.docx").write_bytes(docx)
            if _render(executable, folder) == 0:
                pdf = (folder / "letter.pdf").read_bytes()
                if pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF"):
                    return pdf
    except OSError:
        pass
    raise PDFConversionError("DMS could not create the PDF. The saved Word letter is still available.")
