"""
web.py
======
Interface web (acompanhar e administrar as sessões pelo navegador): http://<IP da VM>:<porta>/

Entrada igual à do app: nome + SECRET_LOGIN (do .env da API). Conferido NO SERVIDOR:
o navegador nunca recebe o SECRET_LOGIN nem o API_SECRET.

  POST /web/entrar   {nome, secret}  → cookie de sessão (assinado, HttpOnly, SameSite=Strict)
  POST /web/sair                      → apaga o cookie
  GET  /web/eu                        → quem está logado (401 se ninguém)
  GET  /                              → a página (api/app/web/index.html)

Com o cookie, a página usa as mesmas rotas /api/... do app (main.autenticar aceita o cookie).
Proteções:
  - pedidos que mudam algo (POST/PUT/DELETE) exigem também o header X-Web: 1, que outro site
    não consegue mandar (proteção contra CSRF); o cookie é SameSite=Strict
  - 5 secrets errados seguidos no mesmo IP → bloqueado por 5 minutos
  - rotas que entregam cookies das sessões (reservas e credenciais) continuam só para o app e as
    automações (x-api-secret)
"""

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from . import config

logger = logging.getLogger("web")
router = APIRouter()

COOKIE = "receita_web"
PASTA = Path(__file__).parent / "web"
MAX_ERROS, BLOQUEIO_S = 5, 300
_erros: dict[str, list[float]] = {}
_chave: bytes | None = None


def _chave_assinatura() -> bytes:
    """Chave para assinar o cookie, gerada uma vez e guardada no volume (sobrevive a restart)."""
    global _chave
    if _chave is None:
        arquivo = config.DATA_DIR / "web_chave"
        try:
            _chave = bytes.fromhex(arquivo.read_text().strip())
        except (FileNotFoundError, ValueError):
            arquivo.parent.mkdir(parents=True, exist_ok=True)
            _chave = secrets.token_bytes(32)
            arquivo.write_text(_chave.hex())
            try:
                os.chmod(arquivo, 0o600)
            except OSError:
                pass
    return _chave


def configurado() -> bool:
    return bool(config.SECRET_LOGIN or config.SECRET_LOGIN_SHA256)


def secret_ok(valor: str) -> bool:
    valor = valor or ""
    if config.SECRET_LOGIN:
        return hmac.compare_digest(valor, config.SECRET_LOGIN)
    if config.SECRET_LOGIN_SHA256:
        return hmac.compare_digest(hashlib.sha256(valor.encode()).hexdigest(), config.SECRET_LOGIN_SHA256)
    return False


def _assinar(dados: dict) -> str:
    corpo = base64.urlsafe_b64encode(json.dumps(dados, ensure_ascii=False).encode()).decode().rstrip("=")
    assinatura = hmac.new(_chave_assinatura(), corpo.encode(), hashlib.sha256).hexdigest()
    return f"{corpo}.{assinatura}"


def usuario(request: Request) -> str | None:
    """Nome de quem entrou pela web (cookie válido e não vencido), ou None."""
    token = request.cookies.get(COOKIE) or ""
    corpo, _, assinatura = token.partition(".")
    if not corpo or not assinatura:
        return None
    esperado = hmac.new(_chave_assinatura(), corpo.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(assinatura, esperado):
        return None
    try:
        dados = json.loads(base64.urlsafe_b64decode(corpo + "=" * (-len(corpo) % 4)))
    except Exception:
        return None
    if dados.get("exp", 0) < time.time():
        return None
    return dados.get("nome")


def _ip(request: Request) -> str:
    return request.client.host if request.client else "?"


class Entrada(BaseModel):
    nome: str
    secret: str


@router.post("/web/entrar")
async def entrar(e: Entrada, request: Request, response: Response):
    ip = _ip(request)
    agora = time.time()
    recentes = [t for t in _erros.get(ip, []) if agora - t < BLOQUEIO_S]
    _erros[ip] = recentes
    if len(recentes) >= MAX_ERROS:
        raise HTTPException(429, f"Muitas tentativas erradas. Tente de novo em {int(BLOQUEIO_S - (agora - recentes[0])) // 60 + 1} min.")
    nome = " ".join((e.nome or "").split())[:60]
    if not nome:
        raise HTTPException(400, "Digite seu nome.")
    if not configurado():
        raise HTTPException(503, "SECRET_LOGIN não configurado no .env da API.")
    if not secret_ok(e.secret):
        recentes.append(agora)
        logger.warning(f"[web] secret incorreto para '{nome}' (IP {ip}, {len(recentes)}/{MAX_ERROS})")
        raise HTTPException(401, "Secret incorreto.")
    _erros.pop(ip, None)
    validade = int(config.WEB_SESSAO_HORAS * 3600)
    response.set_cookie(COOKIE, _assinar({"nome": nome, "exp": int(agora) + validade}), max_age=validade,
                        httponly=True, samesite="strict", secure=False, path="/")
    logger.info(f"[web] {nome} entrou pela web (IP {ip})")
    return {"ok": True, "nome": nome, "expira_em_h": config.WEB_SESSAO_HORAS}


@router.post("/web/sair")
async def sair(response: Response):
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/web/eu")
async def eu(request: Request):
    nome = usuario(request)
    if not nome:
        raise HTTPException(401, "Não autenticado")
    return {"ok": True, "nome": nome}


@router.get("/", include_in_schema=False)
async def pagina():
    return FileResponse(PASTA / "index.html", headers={"Cache-Control": "no-store"})


@router.get("/web/{arquivo}", include_in_schema=False)
async def estatico(arquivo: str):
    if arquivo not in ("app.js", "estilo.css"):
        raise HTTPException(404)
    return FileResponse(PASTA / arquivo, headers={"Cache-Control": "no-store"})
