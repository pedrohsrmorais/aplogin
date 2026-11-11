"""
pdf.py
======
Texto do PDF de uma procuração "Ativa", na mesma cascata do RPA Proc Eletrônica:
PyMuPDF (fitz) → pypdf → OCR (Tesseract, português), escalando só se o texto ainda for
insuficiente (_texto_pdf_suficiente). Funções síncronas (CPU): chame via asyncio.to_thread.
"""

import functools
import io
import logging
import os
import re
import time
from datetime import datetime
from pathlib import Path

from .regras import _texto_pdf_suficiente

logger = logging.getLogger("rpa_proc.pdf")


def _fitz(pdf_bytes: bytes) -> str:
    """Igual ao _extrair_texto_fitz do RPA."""
    try:
        import fitz  # PyMuPDF
    except ImportError:
        logger.debug("PyMuPDF (fitz) não instalado; pulando extração via fitz.")
        return ""
    try:
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            texto = "\n".join(p for p in (page.get_text("text") or "" for page in doc) if p)
        logger.info(f"Texto extraído via fitz ({len(texto)} caracteres).")
        return texto
    except Exception as e:
        logger.warning(f"Falha ao extrair texto via fitz: {e}")
        return ""


def _pypdf(pdf_bytes: bytes) -> str:
    """Igual ao _extrair_texto_pypdf do RPA."""
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.error("pypdf não instalado.")
        return ""
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        partes = []
        for page in reader.pages:
            try:
                partes.append(page.extract_text() or "")
            except Exception as e:
                logger.warning(f"Falha ao extrair página (pypdf): {e}")
        texto = "\n".join(p for p in partes if p)
        logger.info(f"Texto extraído via pypdf ({len(texto)} caracteres).")
        return texto
    except Exception as e:
        logger.warning(f"Erro ao parsear o PDF (pypdf): {e}")
        return ""


def ocr_disponivel() -> bool:
    """Igual ao _configurar_tesseract do RPA: TESSERACT_CMD do .env ou o tesseract do PATH
    (no Docker ele está no PATH: tesseract-ocr + tesseract-ocr-por)."""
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


@functools.lru_cache(maxsize=1)
def versao_ocr() -> str | None:
    """Versão do Tesseract e se tem português (calculada uma vez: o status é consultado a cada 2 s)."""
    try:
        import pytesseract
        if not ocr_disponivel():
            return None
        idiomas = pytesseract.get_languages(config="")
        return f"Tesseract {pytesseract.get_tesseract_version()} ({'por' if 'por' in idiomas else 'SEM por'})"
    except Exception:
        return None


def _ocr(pdf_bytes: bytes, lang: str = "por", dpi: int = 300) -> str:
    """Igual ao _ocr_pdf do RPA: cada página renderizada a 300 dpi e lida em português.
    Uma página que falha não descarta as outras."""
    try:
        import fitz
        import pytesseract
        from PIL import Image
    except ImportError as e:
        logger.warning(f"OCR indisponível (dependência Python ausente): {e}")
        return ""
    if not ocr_disponivel():
        logger.warning("Binário do Tesseract não encontrado (idioma 'por'). Instale o Tesseract-OCR "
                       "e/ou defina TESSERACT_CMD no .env. OCR ignorado.")
        return ""
    try:
        partes = []
        with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
            for i, page in enumerate(doc):
                inicio = time.monotonic()
                img = Image.open(io.BytesIO(page.get_pixmap(dpi=dpi).tobytes("png")))
                try:
                    partes.append(pytesseract.image_to_string(img, lang=lang) or "")
                    logger.debug(f"OCR página {i}: {len(partes[-1])} caracteres em {time.monotonic() - inicio:.1f}s")
                except Exception as e:
                    logger.warning(f"Tesseract falhou na página {i}: {e}")
        texto = "\n".join(p for p in partes if p)
        logger.info(f"Texto extraído via OCR/Tesseract ({len(texto)} caracteres).")
        return texto
    except Exception as e:
        logger.warning(f"Falha no OCR do PDF: {e}")
        return ""


def extrair_texto(pdf_bytes: bytes) -> tuple[str, str]:
    """(texto, método): método = fitz | pypdf | ocr | insuficiente | sem_pdf.
    Mesma cascata do _extrair_texto_pdf_ativa do RPA: só sobe de nível se o texto ainda for
    insuficiente, e só troca de texto se o novo for MAIOR."""
    if not pdf_bytes:
        logger.warning("Não foi possível obter os bytes do PDF.")
        return "", "sem_pdf"
    logger.debug(f"PDF recebido: {len(pdf_bytes)} bytes")
    texto, metodo = _fitz(pdf_bytes), "fitz"
    if not _texto_pdf_suficiente(texto):
        t = _pypdf(pdf_bytes)
        if len(t) > len(texto):
            texto, metodo = t, "pypdf"
    if not _texto_pdf_suficiente(texto):
        logger.info("Texto insuficiente — acionando OCR (Tesseract/por)...")
        t = _ocr(pdf_bytes)
        if len(t) > len(texto):
            texto, metodo = t, "ocr"
    if not _texto_pdf_suficiente(texto):
        metodo = "insuficiente"
    logger.debug(f"Extração do PDF: método final {metodo}, {len(texto)} caracteres")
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
