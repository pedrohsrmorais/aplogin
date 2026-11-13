"""
store.py
========
Persistência das sessões em DATA_DIR/sessions/<certificado>/<sessão>.json
(ex.: sessions/8/3.json = certificado 8, sessão 3).

Campos de uma sessão:
    id                    id do certificado
    sessao                número da sessão dentro do certificado (1..N)
    status                "active" (ativa e livre) | "busy" (ocupada por uma reserva)
                          | "inactive" | "sem_login"
    motivo                por que está inativa (ou o último aviso)
    logged_in_at          quando o app desktop enviou o login
    last_check_at         última vez que a API abriu a página com esta sessão
    cookies               formato Playwright (name, value, domain, path, expires, ...)
    origin, local_storage, session_storage, user_agent   (capturados no login)
    titular_cnpj          CNPJ logado (lido do cabeçalho da página, se possível)
    reserva               só com status "busy": token, cliente, inicio, expira_em, renovada_em
    usos, ultimo_uso      quantas reservas já teve e quando foi a última
    ultima_reserva        cliente/início/fim/resultado da última reserva concluída

Versões antigas guardavam UMA sessão por certificado em sessions/<id>.json: ao subir, ela vira
a sessão 1 do certificado (sessions/<id>/1.json).
"""

import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from . import config

logger = logging.getLogger("api")


def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def iso_de(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()


def idade_s(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (datetime.now(tz=timezone.utc) - dt).total_seconds()


def _caminho(cert_id: int, sessao: int) -> Path:
    return config.SESSIONS_DIR / str(int(cert_id)) / f"{int(sessao)}.json"


def _caminho_html(cert_id: int, sessao: int) -> Path:
    return config.HTML_DIR / f"{int(cert_id)}_{int(sessao)}.html"


def preparar_diretorios():
    config.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    config.HTML_DIR.mkdir(parents=True, exist_ok=True)
    _migrar_formato_antigo()


def _migrar_formato_antigo():
    """sessions/<id>.json (uma sessão por certificado) → sessions/<id>/1.json."""
    for antigo in config.SESSIONS_DIR.glob("*.json"):
        if not antigo.stem.isdigit():
            continue
        destino = _caminho(int(antigo.stem), 1)
        if destino.exists():
            continue
        try:
            dados = json.loads(antigo.read_text(encoding="utf-8"))
            dados.update({"id": int(antigo.stem), "sessao": 1})
            dados.pop("recebidas", None)       # a lista de CNPJs não é mais guardada
            destino.parent.mkdir(parents=True, exist_ok=True)
            _gravar_arquivo(destino, dados)
            antigo.rename(antigo.with_suffix(".json.migrado"))
            logger.info(f"[store] sessão antiga do certificado {antigo.stem} migrada para a sessão 1")
        except Exception:
            logger.exception(f"[store] não consegui migrar {antigo}")


def vazia(cert_id: int, sessao: int) -> dict:
    return {"id": int(cert_id), "sessao": int(sessao), "status": "sem_login", "motivo": "nenhum login enviado ainda"}


def ler(cert_id: int, sessao: int) -> dict:
    """Sessão salva; sem arquivo = sessão vazia (nenhum login enviado ainda)."""
    try:
        dados = json.loads(_caminho(cert_id, sessao).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return vazia(cert_id, sessao)
    dados.setdefault("id", int(cert_id))
    dados.setdefault("sessao", int(sessao))
    return dados


def _gravar_arquivo(path: Path, data: dict):
    """Escreve em .tmp e troca: quem lê nunca vê o JSON pela metade."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def gravar(cert_id: int, sessao: int, data: dict):
    path = _caminho(cert_id, sessao)
    path.parent.mkdir(parents=True, exist_ok=True)
    _gravar_arquivo(path, {**data, "id": int(cert_id), "sessao": int(sessao)})


def apagar(cert_id: int, sessao: int):
    for path in (_caminho(cert_id, sessao), _caminho_html(cert_id, sessao)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def gravar_html(cert_id: int, sessao: int, html: str):
    _caminho_html(cert_id, sessao).write_text(html or "", encoding="utf-8")


def ler_html(cert_id: int, sessao: int) -> str | None:
    try:
        return _caminho_html(cert_id, sessao).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
