import io
from pathlib import Path

from pdfminer.high_level import extract_text as pdfminer_extract
from pypdf import PdfReader

from backend.core.logging import get_logger

logger = get_logger(__name__)

SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".txt"}


def _extract_pdf(file_bytes: bytes) -> str:
    text = ""
    try:
        reader = PdfReader(io.BytesIO(file_bytes))
        for page in reader.pages:
            page_text = page.extract_text()
            if page_text:
                text += page_text + "\n"
    except Exception as exc:
        logger.warning("pypdf failed: %s", exc)

    if not text.strip():
        try:
            text = pdfminer_extract(io.BytesIO(file_bytes)) or ""
        except Exception as exc:
            logger.warning("pdfminer failed: %s", exc)

    return text


def _extract_docx(file_bytes: bytes) -> str:
    try:
        from docx import Document

        document = Document(io.BytesIO(file_bytes))
        return "\n".join(paragraph.text for paragraph in document.paragraphs)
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
        text = file_bytes.decode("utf-8", errors="ignore")

    return text.strip()
