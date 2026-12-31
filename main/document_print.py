"""Make a temporary PDF for one uploaded document without changing the case."""

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps

from .demand_pdf import PDFConversionError, convert_to_pdf
from .document_types import CONTENT_TYPES, decode_text


def image_pdf(stream):
    with Image.open(stream, formats=("JPEG", "PNG")) as scan:
        if scan.width * scan.height > 50_000_000 or getattr(scan, "n_frames", 1) != 1:
            raise PDFConversionError("Use the original file for this image.")
        ImageOps.exif_transpose(scan, in_place=True)
        # Fit the scan on one US Letter page, leaving a quarter-inch margin.
        page_size = (2550, 3300) if scan.height >= scan.width else (3300, 2550)
        page = Image.new("RGB", page_size, "white")
        mode = "RGBA" if scan.has_transparency_data else "RGB"
        fitted = ImageOps.contain(scan.convert(mode), (page.width - 150, page.height - 150), Image.Resampling.LANCZOS)
        offset = ((page.width - fitted.width) // 2, (page.height - fitted.height) // 2)
        page.paste(fitted, offset, fitted.getchannel("A") if mode == "RGBA" else None)
        output = BytesIO()
        page.save(output, "PDF", resolution=300, quality=95)
        return output.getvalue()


def print_pdf(document, stream):
    extension = Path(document.filename).suffix.lower()
    if CONTENT_TYPES.get(extension) != document.content_type or stream.size != document.size:
        raise PDFConversionError("The saved document has changed.")
    try:
        if extension in {".jpg", ".jpeg", ".png"}:
            return image_pdf(stream)
        data = stream.read()
        if extension == ".pdf":
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
                raise PDFConversionError("Incomplete PDF.")
            return data
        if extension == ".txt":
            data = decode_text(data).encode("utf-8")
        return convert_to_pdf(data, extension)
    except (Image.DecompressionBombError, ValueError, SyntaxError) as error:
        raise PDFConversionError("Could not read this document.") from error
