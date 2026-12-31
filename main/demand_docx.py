"""Validate a Word master and fill literal bracket fields without evaluating template code."""

import re
from bisect import bisect_right
from io import BytesIO
from itertools import accumulate, islice
from xml.dom import minidom
from xml.parsers.expat import ExpatError
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZlibError

# Required in every master.
FIELDS = (
    "DATE",
    "INSURANCE COMPANY NAMES",
    "INSURANCE COMPANY CONTACT NAME",
    "INSURANCE COMPANY ADDRESS",
    "POLICY HOLDER LAST NAME, FIRST NAME",
    "CLAIM / POLICY NUMBER",
    "PATIENT LAST NAME, FIRST NAME",
    "MEDICAL SERVICE PROVIDER NAME",
    "PROVIDER CHARGE",
    "AMOUNT PAID",
    "BALANCE",
    "SERVICE START DATE",
    "SERVICE END DATE",
    "MEDICAL SERVICE PROVIDER TAX ID",
    "CERTIFIED MAIL TRACKING NUMBER",
)
# Older Word masters can still be used. Leave the retired placeholder blank.
LEGACY_DEPARTMENT_FIELD = "DEPARTMENT, IF AVAILABLE"
SUPPORTED_FIELDS = (*FIELDS, LEGACY_DEPARTMENT_FIELD)
MAX_DOCX_SIZE = 10 * 1024 * 1024
WORD = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
DOCUMENT_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
FIELD = re.compile(r"\[([^\[\]]+)\]")
UNSAFE = "Use a plain .docx without macros, embedded objects or external resources."


class TemplateError(ValueError):
    pass


def _read_parts(data):
    if len(data) > MAX_DOCX_SIZE:
        raise TemplateError("Choose a Word document no larger than 10 MB.")
    with ZipFile(BytesIO(data)) as archive:
        items = archive.infolist()
        if len(items) > 512 or sum(i.file_size for i in items) > 25 * 1024 * 1024:
            raise TemplateError("The expanded Word document is too large.")
        parts = {}
        seen = set()
        for item in items:
            name = item.filename.lower()
            if (name in seen or name.startswith("/") or ".." in name.split("/")
                    or "\\" in name or item.flag_bits & 1
                    or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    or any(s in name for s in ("vbaproject", "/activex/", "/embeddings/"))):
                raise TemplateError(UNSAFE)
            seen.add(name)
            parts[item.filename] = archive.read(item)
    if not {"word/document.xml", "[Content_Types].xml", "_rels/.rels"} <= parts.keys():
        raise TemplateError("Choose a valid Word .docx file.")
    return parts


def _check_part(name, doc):
    if name == "[Content_Types].xml":
        types = {el.getAttribute("PartName"): el.getAttribute("ContentType")
                 for el in doc.getElementsByTagNameNS("*", "Override")}
        if types.get("/word/document.xml") != DOCUMENT_TYPE:
            raise TemplateError("Choose a standard Word .docx document.")
        if any(re.search(r"macroenabled|vbaProject|activex|oleObject", t, re.I) for t in types.values()):
            raise TemplateError(UNSAFE)
    if name.lower().endswith(".rels"):
        main = False
        for rel in doc.getElementsByTagNameNS("*", "Relationship"):
            kind = rel.getAttribute("Type").split("/")[-1]
            target = rel.getAttribute("Target").strip()
            if kind == "officeDocument" and target.lstrip("/") == "word/document.xml":
                main = True
            if kind in {"oleObject", "package", "control", "vbaProject", "aFChunk"}:
                raise TemplateError(UNSAFE)
            if rel.getAttribute("TargetMode").lower() == "external" or re.match(r"(?:\w+:|//|\\)", target):
                if kind != "hyperlink" or not re.match(r"(?:https?://|mailto:)", target, re.I):
                    raise TemplateError(UNSAFE)
        if name == "_rels/.rels" and not main:
            raise TemplateError("Choose a valid Word .docx file.")
    if name == "word/document.xml":
        root = doc.documentElement
        if (root.namespaceURI, root.localName) != (WORD, "document") or not root.getElementsByTagNameNS(WORD, "body"):
            raise TemplateError("The Word document has no body.")
    # Word may split one field instruction across multiple runs.
    instructions = "".join(_text(e) for e in doc.getElementsByTagNameNS(WORD, "instrText"))
    instructions += " " + " ".join(e.getAttributeNS(WORD, "instr") for e in doc.getElementsByTagNameNS(WORD, "fldSimple"))
    if re.search(r"\b(?:DDE(?:AUTO)?|LINK|INCLUDEPICTURE|INCLUDETEXT|IMPORT|DATABASE|MACROBUTTON)\b",
                 instructions, re.I):
        raise TemplateError(UNSAFE)


def _text(node):
    return "".join(child.data for child in node.childNodes
                   if child.nodeType in (node.TEXT_NODE, node.CDATA_SECTION_NODE))


def _write_text(node, value):
    # Leave the original run (including fonts, emphasis, etc.) in place.
    doc = node.ownerDocument
    while node.firstChild:
        node.removeChild(node.firstChild)
    node.setAttribute("xml:space", "preserve")
    for i, line in enumerate(value.splitlines() or [""]):
        if i:
            br = doc.createElementNS(WORD, f"{node.prefix}:br" if node.prefix else "br")
            node.parentNode.insertBefore(br, node.nextSibling)
            node = node.parentNode.insertBefore(node.cloneNode(False), br.nextSibling)
        node.appendChild(doc.createTextNode(line))


def _merge(doc, fields, values):
    # Group text by its nearest paragraph so fields cannot cross cells or text boxes.
    paragraphs = {}
    for node in doc.getElementsByTagNameNS(WORD, "t"):
        parent = node.parentNode
        while parent and (parent.namespaceURI, parent.localName) != (WORD, "p"):
            parent = parent.parentNode
        if parent:
            paragraphs.setdefault(parent, []).append(node)
    for nodes in paragraphs.values():
        texts = [_text(node) for node in nodes]
        ends = list(accumulate(map(len, texts)))
        paragraph = "".join(texts)
        matches = list(islice(FIELD.finditer(paragraph), 513))
        if len(fields) + len(matches) > 512:
            raise TemplateError("There are too many fields in this template.")
        if paragraph.count("[") != len(matches) or paragraph.count("]") != len(matches):
            raise TemplateError("Check for missing, empty or nested brackets around the template fields.")
        # Work backwards so each offset still refers to the original text.
        for match in reversed(matches):
            if len(match[1]) > 128:
                raise TemplateError("Check the brackets around the template fields.")
            key = " ".join(match[1].upper().split())
            if not any(c.isalpha() for c in key):  # Numeric citations such as [1].
                continue
            fields.append(key)
            if values is None or key not in SUPPORTED_FIELDS:
                continue
            value = "" if key == LEGACY_DEPARTMENT_FIELD else values.get(key)
            if not isinstance(value, str):
                raise TemplateError(f"Missing value for [{key}].")
            if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value):
                raise TemplateError(f"The value for [{key}] contains an unsupported character.")
            first = bisect_right(ends, match.start())
            last = bisect_right(ends, match.end() - 1)
            start = match.start() - (ends[first - 1] if first else 0)
            stop = match.end() - (ends[last - 1] if last else 0)
            tail = texts[last][stop:]
            texts[first] = texts[first][:start] + value
            if first != last:
                texts[first + 1:last + 1] = [""] * (last - first)
            texts[last] += tail
        if values is not None:
            for node, text in zip(nodes, texts):
                if text != _text(node):
                    _write_text(node, text)


def _process(data, values=None):
    try:
        parts = _read_parts(data)
        fields = []
        for name, part in parts.items():
            if not name.lower().endswith((".xml", ".rels")):
                continue
            if len(part) > 4 * 1024 * 1024 or b"\x00" in part or b"<!DOCTYPE" in part:
                raise TemplateError("Unsupported or oversized Word XML.")
            # DOM retains Word's original namespace prefixes, including mc:Ignorable.
            with minidom.parseString(part.decode("utf-8-sig")) as doc:
                _check_part(name, doc)
                if re.fullmatch(r"word/(document|header\d*|footer\d*|footnotes|endnotes)\.xml", name):
                    _merge(doc, fields, values)
                    if values is not None:
                        parts[name] = doc.toxml(encoding="utf-8")
    except (BadZipFile, ExpatError, UnicodeError, RecursionError, ZlibError, NotImplementedError) as exc:
        raise TemplateError("Choose a valid, unencrypted Word .docx file.") from exc
    errors = []
    missing = [f"[{key}]" for key in FIELDS if key not in fields]
    unknown = sorted(set(fields).difference(SUPPORTED_FIELDS))
    if missing:
        errors.append("Missing fields: " + ", ".join(missing) + ".")
    if unknown:
        errors.append("Unknown fields: " + ", ".join(f"[{key}]" for key in unknown) + ".")
    if errors:
        raise TemplateError(" ".join(errors))
    return parts


def validate_template(data: bytes) -> None:
    _process(data)


def fill_template(data: bytes, values: dict[str, str]) -> bytes:
    parts = _process(data, values)
    output = BytesIO()
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for name, part in parts.items():
            archive.writestr(name, part)
    return output.getvalue()
