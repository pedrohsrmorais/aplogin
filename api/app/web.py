"""
web.py
======
Interface web (acompanhar e administrar as sessões pelo navegador): http://<IP da VM>:<porta>/

Entrada com o login central (apusers): e-mail + senha, conferidos pelo apusers.

  POST /web/entrar   {email, senha}  → cookie de sessão (assinado, HttpOnly, SameSite=Strict)
  POST /web/sair                      → encerra a sessão (aqui e no apusers) e apaga o cookie
  GET  /web/eu                        → quem está logado + permissões (401 se ninguém)
  GET  /web/download/info             → o app desktop está publicado? (nome, tamanho, data)
  GET  /web/download/receita_app.exe  → baixa o app desktop (botão "Download")
  GET  /                              → a página (api/app/web/index.html)

A sessão fica AQUI no servidor (DATA_DIR/web_sessoes.json): o cookie leva só um id aleatório assinado.
Os tokens do apusers nunca chegam ao navegador, e a renovação do token (que é de uso único) acontece
uma vez só, com trava, mesmo com várias abas pedindo ao mesmo tempo.

Com o cookie, a página usa as mesmas rotas /api/... do app (autorizacao.quem_chama aceita o cookie).
Proteções:
  - pedidos que mudam algo (POST/PUT/DELETE) exigem também o header X-Web: 1, que outro site
    não consegue mandar (proteção contra CSRF); o cookie é SameSite=Strict
  - tentativas de senha: limitadas pelo apusers, pelo IP de quem está no navegador (repassado)
  - rotas que entregam cookies das sessões (reservas e credenciais) continuam só para o app e as
    automações
"""

import asyncio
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

from . import acesso, config

logger = logging.getLogger("web")
router = APIRouter()

COOKIE = "receita_web"
PASTA = Path(__file__).parent / "web"
_chave: bytes | None = None
_sessoes: dict[str, dict] | None = None      # id → {access_token, refresh_token, expira, usuario}
_travas: dict[str, asyncio.Lock] = {}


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


def _assinar(dados: dict) -> str:
    corpo = base64.urlsafe_b64encode(json.dumps(dados, ensure_ascii=False).encode()).decode().rstrip("=")
    assinatura = hmac.new(_chave_assinatura(), corpo.encode(), hashlib.sha256).hexdigest()
    return f"{corpo}.{assinatura}"


def _ler_cookie(request: Request) -> str | None:
    """Id da sessão web no cookie (assinatura certa e não vencido), ou None."""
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
    return dados.get("sid")


# ── Sessões web (no servidor) ────────────────────────────────────────────────

def _arquivo() -> Path:
    return config.DATA_DIR / "web_sessoes.json"


def _todas() -> dict[str, dict]:
    global _sessoes
    if _sessoes is None:
        try:
            _sessoes = json.loads(_arquivo().read_text())
        except (FileNotFoundError, ValueError):
            _sessoes = {}
        agora = time.time()
        _sessoes = {k: v for k, v in _sessoes.items() if v.get("expira", 0) > agora}
    return _sessoes


def _gravar():
    arquivo = _arquivo()
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    temporario = arquivo.with_suffix(".tmp")
    temporario.write_text(json.dumps(_todas()))
    try:
        os.chmod(temporario, 0o600)
    except OSError:
        pass
    temporario.replace(arquivo)


def _descartar(sid: str):
    if _todas().pop(sid, None) is not None:
        _gravar()
    _travas.pop(sid, None)


async def usuario(request: Request) -> acesso.Usuario | None:
    """Quem está logado pela web (None = ninguém). Renova o token do apusers quando ele vence.
    Acesso tirado / usuário desativado: a sessão é descartada e o erro (403) sobe com o motivo.
    apusers fora do ar: o erro (503) sobe e a sessão é mantida."""
    sid = _ler_cookie(request)
    s = _todas().get(sid) if sid else None
    if not s:
        return None
    try:
        return await acesso.usuario_do_token(s["access_token"], "web")
    except HTTPException as e:
        codigo = (e.detail or {}).get("codigo") if isinstance(e.detail, dict) else None
        if e.status_code == 503:
            raise
        if codigo != "token_expirado":
            _descartar(sid)
            if e.status_code == 403:
                raise
            return None
    # Token vencido: renova uma vez só (o refresh é de uso único), mesmo com vários pedidos juntos.
    antigo = s["access_token"]
    async with _travas.setdefault(sid, asyncio.Lock()):
        s = _todas().get(sid)
        if not s:
            return None
        if s["access_token"] == antigo:
            try:
                novos = await acesso.renovar(s["refresh_token"])
            except HTTPException as e:
                if e.status_code == 503:
                    raise
                _descartar(sid)
                return None
            s.update(access_token=novos["access_token"], refresh_token=novos["refresh_token"])
            _gravar()
    try:
        return await acesso.usuario_do_token(s["access_token"], "web")
    except HTTPException as e:
        if e.status_code == 503:
            raise
        _descartar(sid)
        return None


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


class Entrada(BaseModel):
    email: str
    senha: str


@router.post("/web/entrar")
async def entrar(e: Entrada, request: Request, response: Response):
    email = (e.email or "").strip().lower()
    if not email or not e.senha:
        raise acesso.erro(400, "Digite o e-mail e a senha.", "requisicao_invalida")
    tokens, u = await acesso.login(email, e.senha, _ip(request), "web")
    sid = secrets.token_urlsafe(32)
    validade = int(config.WEB_SESSAO_HORAS * 3600)
    expira = int(time.time()) + validade
    _todas()[sid] = {"access_token": tokens["access_token"], "refresh_token": tokens["refresh_token"],
                     "expira": expira, "usuario": u.email}
    _gravar()
    response.set_cookie(COOKIE, _assinar({"sid": sid, "exp": expira}), max_age=validade,
                        httponly=True, samesite="strict", secure=False, path="/")
    return {"ok": True, "usuario": u.publico(), "expira_em_h": config.WEB_SESSAO_HORAS}


@router.post("/web/sair")
async def sair(request: Request, response: Response):
    sid = _ler_cookie(request)
    s = _todas().get(sid) if sid else None
    if s:
        u = None
        try:
            u = await acesso.usuario_do_token(s["access_token"], "web")
        except HTTPException:
            pass
        await acesso.sair(s["access_token"], u)
        _descartar(sid)
    response.delete_cookie(COOKIE, path="/")
    return {"ok": True}


@router.get("/web/eu")
async def eu(request: Request):
    u = await usuario(request)
    if not u:
        raise acesso.erro(401, "Não autenticado", "nao_autenticado")
    return {"ok": True, "usuario": u.publico(), "papeis": acesso.PAPEIS}


# ── Download do app desktop ──────────────────────────────────────────────────
# Quem entrou pela web (qualquer papel com acesso ao serviço) baixa o receita_app.exe. O arquivo vem de
# config.APP_DESKTOP_DIR, com nome fixo: nada da URL vira caminho no disco. O .exe não leva segredo
# nenhum (só o API_URL); sem usuário com acesso no apusers, ele não faz nada.

async def _pessoa(request: Request) -> acesso.Usuario:
    u = await usuario(request)
    if not u:
        raise acesso.erro(401, "Entre com o seu usuário (ou a sessão expirou: entre de novo).", "nao_autenticado")
    if not u.pode("ver"):
        raise acesso.erro(403, f"Seu papel ({u.papel}) não permite {acesso.DESCRICAO['ver']}.", "sem_permissao",
                          papel=u.papel)
    return u


def _app_desktop() -> Path | None:
    arquivo = config.APP_DESKTOP_DIR / config.APP_DESKTOP_ARQUIVO
    return arquivo if arquivo.is_file() else None


@router.get("/web/download/info")
async def download_info(request: Request):
    await _pessoa(request)
    arquivo = _app_desktop()
    if not arquivo:
        return {"ok": True, "disponivel": False, "arquivo": config.APP_DESKTOP_ARQUIVO}
    st = arquivo.stat()
    return {"ok": True, "disponivel": True, "arquivo": arquivo.name, "tamanho": st.st_size,
            "atualizado_em": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(st.st_mtime))}


@router.get(f"/web/download/{config.APP_DESKTOP_ARQUIVO}", include_in_schema=False)
async def download_app(request: Request):
    u = await _pessoa(request)
    arquivo = _app_desktop()
    if not arquivo:
        raise acesso.erro(404, "O app desktop ainda não foi publicado neste servidor. Avise o responsável pela API.",
                          "app_indisponivel")
    acesso.registrar_acao(u, "baixar_app", arquivo.name, tamanho=arquivo.stat().st_size)
    logger.info(f"[web] {u.rotulo} baixou o app desktop ({arquivo.name})")
    return FileResponse(arquivo, filename=arquivo.name, media_type="application/vnd.microsoft.portable-executable",
                        headers={"Cache-Control": "no-store"})


@router.get("/", include_in_schema=False)
async def pagina():
    return FileResponse(PASTA / "index.html", headers={"Cache-Control": "no-store"})


@router.get("/web/{arquivo}", include_in_schema=False)
async def estatico(arquivo: str):
    if arquivo not in ("app.js", "estilo.css"):
        raise HTTPException(404)
    return FileResponse(PASTA / arquivo, headers={"Cache-Control": "no-store"})
