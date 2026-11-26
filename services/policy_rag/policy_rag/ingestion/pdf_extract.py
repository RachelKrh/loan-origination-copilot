from __future__ import annotations

import re
import os
from pathlib import Path

from pypdf import PdfReader

from policy_rag.schemas.models import PageText


def normalize_text(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _ocr_page(path: Path, page_index: int, language: str) -> str:
    try:
        import pypdfium2
        import pytesseract
    except ImportError as exc:
        raise RuntimeError(
            "OCR is enabled but optional OCR packages are missing; install requirements-ocr.txt."
        ) from exc
    tesseract_cmd = os.getenv("TESSERACT_CMD")
    if tesseract_cmd:
        pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
    document = pypdfium2.PdfDocument(str(path))
    bitmap = document[page_index].render(scale=2)
    image = bitmap.to_pil()
    try:
        return normalize_text(pytesseract.image_to_string(image, lang=language))
    except Exception as exc:
        raise RuntimeError(
            f"OCR failed on page {page_index + 1}; check the Tesseract installation and language data: {exc}"
        ) from exc


def extract_pdf_pages(
    path: Path, *, ocr_enabled: bool = False, ocr_lang: str = "eng"
) -> tuple[list[PageText], list[str]]:
    try:
        reader = PdfReader(str(path), strict=False)
    except Exception as exc:
        raise ValueError(f"Unable to read PDF {path.name}: {exc}") from exc
    if reader.is_encrypted:
        try:
            if reader.decrypt("") == 0:
                raise ValueError(f"Encrypted PDF requires a password: {path.name}")
        except Exception as exc:
            raise ValueError(f"Encrypted PDF cannot be opened: {path.name}") from exc
    pages: list[PageText] = []
    warnings: list[str] = []
    for number, page in enumerate(reader.pages, start=1):
        try:
            text = normalize_text(page.extract_text() or "")
        except Exception as exc:
            warnings.append(f"Page {number} text extraction failed: {exc}")
            text = ""
        if not text:
            if ocr_enabled:
                try:
                    text = _ocr_page(path, number - 1, ocr_lang)
                    if text:
                        warnings.append(f"Page {number} text was recovered with OCR.")
                    else:
                        warnings.append(f"OCR produced no text for page {number}.")
                except RuntimeError as exc:
                    warnings.append(str(exc))
            else:
                warnings.append(
                    f"Page {number} has no extractable text; OCR is disabled."
                )
        elif text.count("\ufffd") > max(3, len(text) // 100):
            warnings.append(f"Page {number} may contain text-encoding noise.")
        pages.append(PageText(page_number=number, text=text))
    if not pages:
        raise ValueError(f"PDF has no pages: {path.name}")
    if not any(item.text for item in pages):
        warnings.append("Document has no extractable text.")
    return pages, warnings
