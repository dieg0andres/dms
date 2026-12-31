"""Recognize file formats without opening documents in an editor or extracting archives."""

import codecs
import re
from zipfile import BadZipFile, ZipFile


CONTENT_TYPES = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pages": "application/vnd.apple.pages",
    ".txt": "text/plain",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
}
SIGNATURES = {
    ".pdf": b"%PDF-",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".png": b"\x89PNG\r\n\x1a\n",
}


def decode_text(data):
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return data.decode("utf-32")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")  # Older Windows text exports.


def is_text(data):
    text = decode_text(data)
    return bool(text) and not re.search(r"[\x00-\x08\x0b\x0e-\x1f\x7f-\x9f]", text)


def matches_format(upload, extension):
    try:
        header = upload.read(8)
        if extension in SIGNATURES:
            return header.startswith(SIGNATURES[extension])
        if extension == ".doc":
            # The compound-file header alone also matches old Excel and PowerPoint files.
            return header == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" and (
                "WordDocument\0".encode("utf-16-le") in upload.read()
            )
        if extension == ".txt":
            return not header.startswith(b"%PDF-") and is_text(header + upload.read())
        if extension not in {".docx", ".pages"} or not header.startswith(b"PK\x03\x04"):
            return False
        # Inspect the directory only, never unpack or execute uploaded content.
        with ZipFile(upload) as archive:
            names = {entry.filename for entry in archive.infolist() if entry.file_size > 0}
        if extension == ".docx":
            return {"[Content_Types].xml", "word/document.xml"} <= names and not any(
                name.lower().endswith("vbaproject.bin") for name in names
            )
        # Current Pages files and older single-file iWork layouts.
        return "Index/Document.iwa" in names or (
            "Index.zip" in names and "Metadata/Properties.plist" in names
        ) or bool({"index.xml", "index.xml.gz"} & names and "QuickLook/Thumbnail.jpg" in names)
    except (BadZipFile, UnicodeError, ValueError):
        return False
    finally:
        upload.seek(0)
