"""
store.py
========
Persistência das sessões em DATA_DIR/sessions/<id>.json (uma por certificado).

Campos de uma sessão:
    id, status ("active" | "inactive" | "sem_login"), motivo,
    logged_in_at          quando o app desktop enviou o login
    last_check_at         última vez que a API abriu a página com esta sessão
    cookies               formato Playwright (name, value, domain, path, expires, ...)
    origin, local_storage, session_storage, user_agent   (capturados no login)
    titular_cnpj          CNPJ logado (lido do cabeçalho da página, se possível)
    recebidas             última lista lida da aba "Recebidas"
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from . import config


def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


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


def _caminho(session_id: int) -> Path:
    return config.SESSIONS_DIR / f"{int(session_id)}.json"


def preparar_diretorios():
    config.SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    config.HTML_DIR.mkdir(parents=True, exist_ok=True)


def ler(session_id: int) -> dict:
    """Sessão salva; sem arquivo = sessão vazia (nenhum login enviado ainda)."""
    try:
        return json.loads(_caminho(session_id).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"id": int(session_id), "status": "sem_login", "motivo": "nenhum login enviado ainda"}


def gravar(session_id: int, data: dict):
    """Escreve em .tmp e troca: quem lê nunca vê o JSON pela metade."""
    path = _caminho(session_id)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def gravar_html(session_id: int, html: str):
    (config.HTML_DIR / f"{int(session_id)}.html").write_text(html or "", encoding="utf-8")


def ler_html(session_id: int) -> str | None:
    try:
        return (config.HTML_DIR / f"{int(session_id)}.html").read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
