from io import BytesIO
from unittest import TestCase
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from .demand_docx import (
    DOCUMENT_TYPE, FIELDS, MAX_DOCX_SIZE, WORD, TemplateError, fill_template, validate_template,
)

REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = "http://schemas.openxmlformats.org/package/2006/relationships"
ALL = " ".join(f"[{key}]" for key in FIELDS)
VALUES = {key: f"value {index}" for index, key in enumerate(FIELDS)}


def sample_docx(text=None, *, body=None, extra=None):
    if body is None:
        body = f'<w:p><w:r><w:t>{escape(ALL if text is None else text)}</w:t></w:r></w:p>'
    parts = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/word/document.xml" ContentType="{DOCUMENT_TYPE}"/></Types>'
        ),
        "_rels/.rels": (
            f'<Relationships xmlns="{RELS}"><Relationship Id="rId1" Type="{REL}/officeDocument" '
            'Target="word/document.xml"/></Relationships>'
        ),
        "word/document.xml": (
            f'<w:document xmlns:w="{WORD}" xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
            'xmlns:w14="http://schemas.microsoft.com/office/word/2010/wordml" mc:Ignorable="w14">'
            f'<w:body>{body}</w:body></w:document>'
        ),
        **(extra or {}),
    }
    result = BytesIO()
    with ZipFile(result, "w", ZIP_DEFLATED) as doc:
        for name, content in parts.items():
            doc.writestr(name, content)
    return result.getvalue()


class DemandDocxTests(TestCase):
    def test_optional_department_preserves_its_line_and_run_formatting(self):
        source = sample_docx(body=f"""
            <w:p><w:r><w:t>{ALL}</w:t></w:r></w:p>
            <w:p><w:r><w:rPr><w:b/></w:rPr><w:t>[DEPART</w:t></w:r>
                 <w:r><w:t>MENT,   if available]</w:t></w:r></w:p>
            <w:p><w:r><w:t>[INSURANCE COMPANY ADDRESS]</w:t></w:r></w:p>""")
        validate_template(source)
        for extra, expected in (({}, ""), ({"DEPARTMENT, IF AVAILABLE": "Claims & Appeals"}, "Claims & Appeals")):
            with self.subTest(expected=expected), ZipFile(BytesIO(fill_template(source, VALUES | extra))) as doc:
                paragraphs = ET.fromstring(doc.read("word/document.xml")).findall(".//{*}p")
                self.assertEqual(len(paragraphs), 3)
                self.assertIsNotNone(paragraphs[1].find(".//{*}b"))
                self.assertEqual("".join(t.text or "" for t in paragraphs[1].findall(".//{*}t")), expected)
                self.assertEqual(paragraphs[2].find(".//{*}t").text, VALUES["INSURANCE COMPANY ADDRESS"])

    def test_fill_splits_repeats_and_line_breaks_preserving_styles_and_literals(self):
        body = f"""
            <w:p><w:r><w:t>{ALL}</w:t></w:r></w:p>
            <w:tbl><w:tr><w:tc><w:p>
              <w:pPr><w:numPr><w:numId w:val="2"/></w:numPr></w:pPr>
              <w:r><w:rPr><w:b/></w:rPr><w:t>To [medical </w:t></w:r>
              <w:r><w:t> service provider</w:t></w:r>
              <w:r><w:t> NAME ], $[BALANCE], $[BALANCE] [1]</w:t></w:r>
              <w:r><w:t>[INSURANCE COMPANY ADDRESS]</w:t></w:r>
            </w:p></w:tc></w:tr></w:tbl>"""
        source = sample_docx(body=body, extra={"word/media/image1.png": b"unchanged"})
        values = VALUES | {
            "MEDICAL SERVICE PROVIDER NAME": "A & B <Clinic> [DATE]",
            "INSURANCE COMPANY ADDRESS": "Unit 2\r\n123 Example St\nExample",
            "BALANCE": "1,005.00",
        }
        validate_template(source)
        with ZipFile(BytesIO(fill_template(source, values))) as doc:
            xml = doc.read("word/document.xml")
            self.assertIn(b'xmlns:w14=', xml)
            self.assertIn(b'mc:Ignorable="w14"', xml)
            self.assertEqual(doc.read("word/media/image1.png"), b"unchanged")
            root = ET.fromstring(xml)
            table = root.find(".//{*}tbl")
            self.assertIsNotNone(table.find(".//{*}numPr"))
            bold = table.find(".//{*}r")
            self.assertIsNotNone(bold.find(".//{*}b"))
            self.assertEqual(bold.find("{*}t").text, "To A & B <Clinic> [DATE]")
            texts = [node.text for node in table.findall(".//{*}t") if node.text]
            self.assertEqual(texts[1], ", $1,005.00, $1,005.00 [1]")
            self.assertEqual(texts[-3:], ["Unit 2", "123 Example St", "Example"])
            self.assertEqual(len(table.findall(".//{*}br")), 2)

    def test_fields_in_headers_and_footers(self):
        source = sample_docx(ALL.replace("[DATE]", ""), extra={
            f"word/{name}1.xml": f'<x:{tag} xmlns:x="{WORD}"><x:p><x:r><x:t>[DATE]</x:t></x:r></x:p></x:{tag}>'
            for name, tag in (("header", "hdr"), ("footer", "ftr"))
        })
        with ZipFile(BytesIO(fill_template(source, VALUES))) as doc:
            for name in ("header", "footer"):
                self.assertIn(b"<x:t", doc.read(f"word/{name}1.xml"))
                self.assertIn(b"value 0", doc.read(f"word/{name}1.xml"))

    def test_validation_reports_both_missing_and_unrecognized(self):
        bad = sample_docx(ALL.replace("[DATE]", "[WRONG DATE]"))
        for action in (lambda: validate_template(bad), lambda: fill_template(bad, VALUES)):
            with self.assertRaises(TemplateError) as error:
                action()
            self.assertIn("Missing fields: [DATE]", str(error.exception))
            self.assertIn("Unknown fields: [WRONG DATE]", str(error.exception))
        with self.assertRaisesRegex(TemplateError, "Missing value"):
            fill_template(sample_docx(), {})

    def test_mismatched_and_nested_brackets(self):
        for extra in ("[AGENT", "[]", "[[DATE]]", "DATE]"):
            with self.subTest(extra=extra), self.assertRaisesRegex(TemplateError, "brackets"):
                validate_template(sample_docx(ALL + extra))

    def test_corrupt_unsafe_and_oversized_files(self):
        for data in (
            b"not a zip",
            b"a" * (MAX_DOCX_SIZE + 1),
            sample_docx(extra={"word/document.xml": "<broken>"}),
            sample_docx(extra={"word/vbaProject.bin": b"binary"}),
            sample_docx(extra={"word/embeddings/doc.bin": b"binary"}),
            sample_docx(extra={"word/settings.xml": "<!DOCTYPE test><test/>"}),
            sample_docx(extra={"word/big.xml": "x" * (4 * 1024 * 1024 + 1)}),
            sample_docx(body=f"<w:p><w:r><w:t>{ALL}</w:t><w:instrText>INCLUDETEXT</w:instrText></w:r></w:p>"),
        ):
            with self.assertRaises(TemplateError):
                validate_template(data)

    def test_external_hyperlinks_and_blocked_external_resources(self):
        for kind, target, allowed in (
            ("hyperlink", "https://example.org", True),
            ("hyperlink", "mailto:test@example.org", True),
            ("hyperlink", "file:///example.docx", False),
            ("image", "https://example.org/image.png", False),
        ):
            relationships = (
                f'<Relationships xmlns="{RELS}"><Relationship Id="link1" Type="{REL}/{kind}" '
                f'Target="{target}" TargetMode="External"/></Relationships>'
            )
            doc = sample_docx(extra={"word/_rels/document.xml.rels": relationships})
            if allowed:
                validate_template(doc)
            else:
                with self.assertRaises(TemplateError):
                    validate_template(doc)
