"""
google_store.py
===============
Persistência das SESSÕES GOOGLE em DATA_DIR/google/<id>.json (ex.: google/7.json = sessão Google 7).

Sessão Google = a sessão do navegador Google Chrome de uma pessoa (cookies + storage + user agent)
capturada pelo app desktop na página URL_SESSOES_GOOGLE (padrão: a página inicial do portal da Receita),
SEM certificado e SEM login. Não pertence a certificado nenhum: é uma lista livre, com ids 1..GOOGLE_MAX_SESSOES
(padrão 30). Criar ocupa o menor id vago; apagar libera o id.

Campos (os mesmos nomes das sessões de certificado, de propósito: o robô injeta igual):
    sessao                id da sessão Google (1..GOOGLE_MAX_SESSOES)
    status                "active" (livre) | "busy" (ocupada por uma reserva) | "inactive"
    motivo                por que está inativa (ou o último aviso)
    logged_in_at          quando o app desktop enviou a captura
    capturada_por         quem capturou (pessoa do login central) e em qual máquina
    last_check_at         última vez que a API abriu a página com esta sessão
    url                   página onde a sessão foi capturada (a que o robô deve abrir)
    cookies               formato Playwright (name, value, domain, path, expires, ...)
    origin, local_storage, session_storage, user_agent
    reserva               só com status "busy": token, cliente, inicio, expira_em, renovada_em
    usos, ultimo_uso, ultima_reserva

Não reaproveita store.py (sessões de certificado) para que uma mudança aqui nunca mexa nelas.
"""

import json
import os
from pathlib import Path

from . import config
from .store import agora_iso, idade_s, iso_de  # noqa: F401  (helpers de data, só leitura)


class Cheia(Exception):
    """Já existem GOOGLE_MAX_SESSOES sessões Google."""


def _caminho(sessao: int) -> Path:
    return config.GOOGLE_DIR / f"{int(sessao)}.json"


def _caminho_html(sessao: int) -> Path:
    return config.GOOGLE_DIR / "html" / f"{int(sessao)}.html"


def preparar_diretorios():
    (config.GOOGLE_DIR / "html").mkdir(parents=True, exist_ok=True)


def ids() -> list[int]:
    """Ids das sessões Google que existem, em ordem."""
    try:
        return sorted(int(p.stem) for p in config.GOOGLE_DIR.glob("*.json") if p.stem.isdigit())
    except FileNotFoundError:
        return []


def existe(sessao: int) -> bool:
    return _caminho(sessao).exists()


def ler(sessao: int) -> dict | None:
    """Sessão salva; None se não existe."""
    try:
        dados = json.loads(_caminho(sessao).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    dados["sessao"] = int(sessao)
    return dados


def listar() -> list[dict]:
    return [s for s in (ler(n) for n in ids()) if s is not None]


def proximo_id() -> int:
    """Menor id vago. Cheia se já tem GOOGLE_MAX_SESSOES."""
    usados = set(ids())
    for n in range(1, config.GOOGLE_MAX_SESSOES + 1):
        if n not in usados:
            return n
    raise Cheia(f"Já existem {config.GOOGLE_MAX_SESSOES} sessões Google (o limite). Apague uma antes de criar outra.")


def gravar(sessao: int, data: dict):
    """Escreve em .tmp e troca: quem lê nunca vê o JSON pela metade."""
    path = _caminho(sessao)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({**data, "sessao": int(sessao)}, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def apagar(sessao: int):
    for path in (_caminho(sessao), _caminho_html(sessao)):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def gravar_html(sessao: int, html: str):
    _caminho_html(sessao).parent.mkdir(parents=True, exist_ok=True)
    _caminho_html(sessao).write_text(html or "", encoding="utf-8")


def ler_html(sessao: int) -> str | None:
    try:
        return _caminho_html(sessao).read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
