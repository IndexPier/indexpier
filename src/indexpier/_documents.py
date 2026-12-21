"""Optional extraction from an already checked file descriptor's bytes."""

from io import BytesIO
from zipfile import ZipFile
import warnings

FORMATS = {".pdf", ".xlsx", ".docx"}


def _rows(data, suffix):
    stream = BytesIO(data)
    if suffix == ".pdf":
        from pypdf import PdfReader

        doc = PdfReader(stream, strict=True)
        if doc.is_encrypted or len(doc.pages) > 2000:
            return
        for page, obj in enumerate(doc.pages, 1):
            for line in obj.extract_text().splitlines():
                if line.strip():
                    yield f"[page {page}] {line}"
        return

    with ZipFile(stream) as archive:
        if len(archive.filelist) > 4096 or sum(
                part.file_size for part in archive.filelist) > 32 << 20:
            return
    stream.seek(0)
    if suffix == ".docx":
        from docx import Document

        for n, paragraph in enumerate(Document(stream).paragraphs, 1):
            for line in paragraph.text.splitlines():
                if line.strip():
                    yield f"[paragraph {n}] {line}"
    elif suffix == ".xlsx":
        from openpyxl import load_workbook

        book = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
        try:
            for sheet in book.worksheets:
                # Avoid allocating a rectangular grid for sparse worksheets.
                sheet.reset_dimensions()
                for row in sheet.iter_rows():
                    for cell in row:
                        if cell.value is None:
                            continue
                        for line in str(cell.value).splitlines():
                            if line.strip():
                                yield f"[{sheet.title}!{cell.coordinate}] {line}"
        finally:
            book.close()


def extract(data, suffix, limit):
    """Return a bounded text projection. Never expose parser details to MCP."""
    lines = []
    try:
        for line in _rows(data, suffix):
            limit -= len(line.encode()) + 1
            if limit < 0 or "\0" in line:
                return None
            lines.append(line)
    except ImportError:
        warnings.warn("Document skipped. Install indexpier[docs] for PDF, XLSX and DOCX.",
                      RuntimeWarning)
        return None
    except MemoryError:
        raise
    except Exception:
        # Parsers raise unrelated exceptions for broken or unsupported inputs.
        return None
    return "\n".join(lines) or None
