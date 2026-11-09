"""
logs.py
=======
Log técnico da API, para ver e depurar tudo que está rodando (sub-aba Logs do app).

  - memória: os últimos MAX_MEMORIA registros de todos os módulos (GET /api/logs?desde=...)
  - arquivo: DATA_DIR/logs/api.log, com rotação (5 arquivos de 5 MB)

Módulos: rpa_proc (passo a passo do RPA, em DEBUG), session_status (leituras das sessões),
jobs (fila de buscas), api (rotas/arranque), uvicorn (servidor). O log de acesso HTTP do
uvicorn fica de fora (o app consulta a API a cada 2 s e isso só faria barulho).

Um registro pode trazer um anexo (print + HTML do navegador headless no momento de um erro):
logger.warning("...", extra={"anexo": "<execução>/<arquivo>"}).
"""

import logging
import logging.handlers
import threading
import traceback
from collections import deque
from datetime import datetime, timezone

from . import config

MAX_MEMORIA = 20000
NIVEIS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}

_registros: deque = deque(maxlen=MAX_MEMORIA)
_seq = 0
_lock = threading.Lock()
_configurado = False


def _modulo(nome: str) -> str:
    raiz = nome.split(".")[0]
    return {"session_status": "sessoes", "jobs": "fila", "uvicorn": "servidor"}.get(raiz, raiz)


class MemoriaHandler(logging.Handler):
    def emit(self, record: logging.LogRecord):
        global _seq
        try:
            mensagem = record.getMessage()
        except Exception:
            mensagem = str(record.msg)
        exc = "".join(traceback.format_exception(*record.exc_info)) if record.exc_info else None
        with _lock:
            _seq += 1
            _registros.append({
                "seq": _seq,
                "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
                "nivel": record.levelname,
                "modulo": _modulo(record.name),
                "logger": record.name,
                "mensagem": mensagem,
                **({"exc": exc} if exc else {}),
                **({"anexo": record.anexo} if getattr(record, "anexo", None) else {}),
            })


class SemAcessoHttp(logging.Filter):
    def filter(self, record):
        return not record.name.startswith("uvicorn.access")


def configurar():
    """Chamado uma vez no arranque da API."""
    global _configurado
    if _configurado:
        return
    _configurado = True
    formato = logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    if not any(isinstance(h, logging.StreamHandler) for h in raiz.handlers):
        console = logging.StreamHandler()
        console.setFormatter(formato)
        console.setLevel(logging.INFO)
        raiz.addHandler(console)
    memoria = MemoriaHandler(level=logging.DEBUG)
    memoria.addFilter(SemAcessoHttp())
    raiz.addHandler(memoria)
    try:
        pasta = config.DATA_DIR / "logs"
        pasta.mkdir(parents=True, exist_ok=True)
        arquivo = logging.handlers.RotatingFileHandler(pasta / "api.log", maxBytes=5_000_000, backupCount=5,
                                                       encoding="utf-8")
        arquivo.setFormatter(formato)
        arquivo.setLevel(logging.DEBUG)
        arquivo.addFilter(SemAcessoHttp())
        raiz.addHandler(arquivo)
    except OSError as e:
        logging.getLogger("api").warning(f"Sem arquivo de log em {config.DATA_DIR / 'logs'}: {e}")
    # Passo a passo do RPA Proc em DEBUG (na tela e no arquivo; o console fica em INFO)
    logging.getLogger("rpa_proc").setLevel(logging.DEBUG)
    # O uvicorn tem console próprio: só soma os handlers de memória/arquivo (sem duplicar no console)
    for h in raiz.handlers:
        if h is memoria or isinstance(h, logging.handlers.RotatingFileHandler):
            logging.getLogger("uvicorn.error").addHandler(h)


def consultar(desde: int = 0, nivel: str = "DEBUG", modulo: str | None = None, q: str | None = None,
              limite: int = 1000) -> list[dict]:
    minimo = NIVEIS.get((nivel or "DEBUG").upper(), 10)
    q = (q or "").lower().strip()
    with _lock:
        lista = list(_registros)
    saida = [r for r in lista if r["seq"] > desde and NIVEIS.get(r["nivel"], 0) >= minimo
             and (not modulo or r["modulo"] == modulo)
             and (not q or q in (r["mensagem"] + (r.get("exc") or "")).lower())]
    return saida[-limite:]


def ultimo_seq() -> int:
    return _seq


def modulos() -> list[str]:
    with _lock:
        return sorted({r["modulo"] for r in _registros})
