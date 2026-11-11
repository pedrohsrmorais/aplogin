"""
depuracao.py
============
Print + HTML do navegador headless no momento de um erro do RPA Proc (o equivalente ao
capturar_tela do RPA antigo, que salvava em logs/screenshots/). Ficam em
DATA_DIR/rpa_proc/anexos/<execução>/ e aparecem na sub-aba Logs do app ("Ver print").
"""

import logging
import re
from datetime import datetime

from . import registro

logger = logging.getLogger("rpa_proc.depuracao")


def pasta(execucao: str):
    p = registro.pasta() / "anexos" / execucao
    p.mkdir(parents=True, exist_ok=True)
    return p


async def capturar(page, execucao: str, motivo: str) -> str | None:
    """Salva <hora>_<motivo>.png e .html. Devolve o nome do anexo ('<execução>/<arquivo>') ou None."""
    if page is None:
        return None
    base = f"{datetime.now():%H%M%S}_{re.sub(r'[^A-Za-z0-9_-]+', '_', motivo)[:60]}"
    destino = pasta(execucao)
    try:
        await page.screenshot(path=str(destino / f"{base}.png"), full_page=True, timeout=15000)
    except Exception as e:
        logger.debug(f"print não salvo ({motivo}): {e}")
        return None
    try:
        (destino / f"{base}.html").write_text(await page.content(), encoding="utf-8")
    except Exception:
        pass
    return f"{execucao}/{base}.png"


def caminho(anexo: str):
    """Arquivo do anexo, só dentro da pasta de anexos (sem '..')."""
    execucao, _, arquivo = (anexo or "").partition("/")
    if not re.fullmatch(r"[\w.-]+", execucao or "") or not re.fullmatch(r"[\w.-]+\.(png|html)", arquivo or ""):
        return None
    p = registro.pasta() / "anexos" / execucao / arquivo
    return p if p.exists() else None
