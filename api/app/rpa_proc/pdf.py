"""
pdf.py
======
Texto do PDF de uma procuração "Ativa", na mesma cascata do RPA Proc Eletrônica:
PyMuPDF (fitz) → pypdf → OCR (Tesseract, português), escalando só se o texto ainda for
insuficiente (_texto_pdf_suficiente). Funções síncronas (CPU): chame via asyncio.to_thread.
"""

import io
import logging
import os
import re
from datetime import datetime
from pathlib import Path

from .regras import _texto_pdf_suficiente

logger = logging.getLogger("rpa_proc.pdf")


def _fitz(pdf_bytes: bytes) -> str:
    try:
        import fitz  # PyMuPDF
    except ImportError:
        return ""
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            return "\n".join(p for p in (page.get_text("text") or "" for page in doc) if p)
    except Exception as e:
        logger.warning(f"fitz falhou: {e}")
        return ""


def _pypdf(pdf_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        partes = []
        for page in reader.pages:
            try:
                partes.append(page.extract_text() or "")
            except Exception:
                pass
        return "\n".join(p for p in partes if p)
    except Exception as e:
        logger.warning(f"pypdf falhou: {e}")
        return ""


def ocr_disponivel() -> bool:
    try:
        import pytesseract
    except ImportError:
        return False
    cmd = os.environ.get("TESSERACT_CMD")
    if cmd and os.path.exists(cmd):
        pytesseract.pytesseract.tesseract_cmd = cmd
    try:
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def _ocr(pdf_bytes: bytes, lang: str = "por", dpi: int = 300) -> str:
    try:
        import fitz
        import pytesseract
        from PIL import Image
    except ImportError:
        return ""
    if not ocr_disponivel():
        return ""
    try:
        partes = []
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            for page in doc:
                img = Image.open(io.BytesIO(page.get_pixmap(dpi=dpi).tobytes("png")))
                partes.append(pytesseract.image_to_string(img, lang=lang) or "")
        return "\n".join(p for p in partes if p)
    except Exception as e:
        logger.warning(f"OCR falhou: {e}")
        return ""


def extrair_texto(pdf_bytes: bytes) -> tuple[str, str]:
    """(texto, método): método = fitz | pypdf | ocr | insuficiente | sem_pdf."""
    if not pdf_bytes:
        return "", "sem_pdf"
    texto, metodo = _fitz(pdf_bytes), "fitz"
    if not _texto_pdf_suficiente(texto):
        t = _pypdf(pdf_bytes)
        if len(t) > len(texto):
            texto, metodo = t, "pypdf"
    if not _texto_pdf_suficiente(texto):
        t = _ocr(pdf_bytes)
        if len(t) > len(texto):
            texto, metodo = t, "ocr"
    if not _texto_pdf_suficiente(texto):
        metodo = "insuficiente"
    return texto, metodo


def salvar_debug(pasta: Path, pdf_bytes: bytes, texto: str, documento: str | None):
    """PDF + texto de extrações insuficientes, para análise (como logs/debug_pdfs do RPA)."""
    try:
        pasta.mkdir(parents=True, exist_ok=True)
        base = pasta / f"{re.sub(r'[^0-9]', '', documento or '') or 'ativa'}_{datetime.now():%Y%m%d_%H%M%S}"
        if pdf_bytes:
            base.with_suffix(".pdf").write_bytes(pdf_bytes)
        base.with_suffix(".txt").write_text(texto or "", encoding="utf-8")
        return str(base)
    except Exception as e:
        logger.warning(f"Falha ao salvar debug do PDF: {e}")
        return None
