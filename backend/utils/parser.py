import io
from pathlib import Path
import zipfile

from pdfminer.high_level import extract_text as pdfminer_extract
from pypdf import PdfReader

from backend.core.logging import get_logger

logger = get_logger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt"}
MAX_PDF_PAGES = 50
MAX_DOCX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_DOCX_ENTRIES = 500
MAX_DOCX_COMPRESSION_RATIO = 100
MAX_EXTRACTED_CHARS = 150_000


def _extract_pdf(file_bytes: bytes) -> str:
    text = ""
    try:
        reader = PdfReader(io.BytesIO(file_bytes))
        if getattr(reader, "is_encrypted", False):
            try:
                decrypted = reader.decrypt("")
            except Exception as dec_exc:
                raise ValueError(
                    "This PDF is password-protected. Please remove the password and upload again."
                ) from dec_exc
            if not decrypted:
                raise ValueError(
                    "This PDF is password-protected. Please remove the password and upload again."
                )
        if len(reader.pages) > MAX_PDF_PAGES:
            raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit.")
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
            if len(text) >= MAX_EXTRACTED_CHARS:
                break
    except ValueError:
        raise
    except Exception as exc:
        logger.warning("pypdf failed: %s", exc)

    if not text.strip():
        try:
            text = pdfminer_extract(io.BytesIO(file_bytes)) or ""
        except Exception as exc:
            logger.warning("pdfminer failed: %s", exc)

    return text[:MAX_EXTRACTED_CHARS]


def _collect_docx_block_text(container, out_lines: list[str], total_chars: list[int]) -> None:
    if total_chars[0] >= MAX_EXTRACTED_CHARS:
        return
    for paragraph in getattr(container, "paragraphs", []) or []:
        t = (paragraph.text or "").strip()
        if t:
            out_lines.append(t)
            total_chars[0] += len(t) + 1
            if total_chars[0] >= MAX_EXTRACTED_CHARS:
                return
    for table in getattr(container, "tables", []) or []:
        for row in getattr(table, "rows", []) or []:
            seen_cells = set()
            for cell in getattr(row, "cells", []) or []:
                tc = getattr(cell, "_tc", None)
                if tc is not None:
                    tc_id = id(tc)
                    if tc_id in seen_cells:
                        continue
                    seen_cells.add(tc_id)
                _collect_docx_block_text(cell, out_lines, total_chars)
                if total_chars[0] >= MAX_EXTRACTED_CHARS:
                    return


def _extract_docx(file_bytes: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_DOCX_ENTRIES:
                raise ValueError("DOCX archive contains too many entries.")
            total_uncompressed = 0
            names = set()
            for info in infos:
                names.add(info.filename)
                size = max(0, int(info.file_size))
                csize = max(0, int(info.compress_size))
                total_uncompressed += size
                if total_uncompressed > MAX_DOCX_UNCOMPRESSED_BYTES:
                    raise ValueError("DOCX archive exceeds safe uncompressed size limits.")
                if csize > 0 and size > 1024 * 1024 and (size / csize) > MAX_DOCX_COMPRESSION_RATIO:
                    raise ValueError("DOCX archive has an unsafe compression ratio.")
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise ValueError("File is not a valid DOCX archive.")
    except ValueError:
        raise
    except zipfile.BadZipFile as exc:
        raise ValueError("File is not a valid DOCX archive.") from exc

    try:
        from docx import Document

        document = Document(io.BytesIO(file_bytes))
        lines: list[str] = []
        total_chars = [0]
        for section in getattr(document, "sections", []) or []:
            for attr in ("header", "first_page_header", "even_page_header"):
                part = getattr(section, attr, None)
                if part is not None:
                    _collect_docx_block_text(part, lines, total_chars)
        _collect_docx_block_text(document, lines, total_chars)
        for section in getattr(document, "sections", []) or []:
            for attr in ("footer", "first_page_footer", "even_page_footer"):
                part = getattr(section, attr, None)
                if part is not None:
                    _collect_docx_block_text(part, lines, total_chars)
        return "\n".join(lines)[:MAX_EXTRACTED_CHARS]
    except Exception as exc:
        logger.warning("DOCX extraction failed: %s", exc)
        return ""


def parse_resume(file_bytes: bytes, filename: str) -> str:
    """Extract plain text from a PDF, DOCX, or text resume."""
    suffix = Path(filename or "").suffix.lower()

    if suffix == ".pdf":
        text = _extract_pdf(file_bytes)
    elif suffix == ".docx":
        text = _extract_docx(file_bytes)
    else:
        if b"\x00" in file_bytes:
            raise ValueError("Binary files cannot be parsed as plain text resumes.")
        try:
            text = file_bytes.decode("utf-8")[:MAX_EXTRACTED_CHARS]
        except UnicodeDecodeError as exc:
            raise ValueError("Text resumes must be UTF-8 encoded plain text.") from exc

    return text.strip()
