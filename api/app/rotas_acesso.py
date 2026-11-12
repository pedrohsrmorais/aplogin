"""
rotas_acesso.py
===============
Login central para o APP DESKTOP (a web usa /web/entrar) e atividade de app e web.

  POST /api/auth/login     {email, senha}            → tokens do apusers + usuário, papel e permissões
  POST /api/auth/refresh   {refresh_token}           → tokens novos (o refresh antigo deixa de valer)
  POST /api/auth/logout    (Bearer)                  → encerra a sessão no apusers
  POST /api/auth/cadastro  {email, nome, senha, ...} → conta pendente; aprovada, já entra com acesso aqui
  GET  /api/eu             (Bearer ou cookie web)    → usuário, papel e permissões
  POST /api/atividade      (Bearer ou cookie web)    → tempo de tela, ações de tela e presença

O app nunca fala com o apusers: só com esta API, que guarda a chave do serviço.
"""

from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, Field

from . import acesso
from .autorizacao import AUTOMACAO, quem_chama

router = APIRouter()


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


class Login(BaseModel):
    email: str = Field(..., max_length=191)
    senha: str = Field(..., max_length=200)


@router.post("/api/auth/login")
async def login(corpo: Login, request: Request):
    tokens, u = await acesso.login(corpo.email.strip().lower(), corpo.senha, _ip(request), "app")
    return {"ok": True, **tokens, "usuario": u.publico()}


class Renovacao(BaseModel):
    refresh_token: str = Field(..., min_length=10, max_length=300)


@router.post("/api/auth/refresh")
async def refresh(corpo: Renovacao):
    return {"ok": True, **await acesso.renovar(corpo.refresh_token)}


@router.post("/api/auth/logout")
async def logout(authorization: str | None = Header(default=None)):
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    u = None
    if token:
        try:
            u = await acesso.usuario_do_token(token, "app")
        except Exception:
            pass
    await acesso.sair(token, u)
    return {"ok": True}


class Cadastro(BaseModel):
    email: str = Field(..., max_length=191)
    nome: str = Field(..., min_length=2, max_length=160)
    senha: str = Field(..., min_length=8, max_length=200)
    area: str | None = Field(None, max_length=120)
    cargo: str | None = Field(None, max_length=120)
    justificativa: str | None = Field(None, max_length=1000)


@router.post("/api/auth/cadastro", status_code=202)
async def cadastro(corpo: Cadastro, request: Request):
    r = await acesso.cadastrar(corpo.email.strip().lower(), corpo.nome.strip(), corpo.senha, _ip(request),
                               area=corpo.area, job_title=corpo.cargo, justification=corpo.justificativa)
    return {"ok": True, "pending": True, "message": r.get("message")}


async def _pessoa(ator=Depends(quem_chama)) -> acesso.Usuario:
    if ator is AUTOMACAO:
        raise acesso.erro(403, "Rota de pessoas (app desktop ou web), não de automações.", "so_pessoas")
    return ator


@router.get("/api/eu")
async def eu(u: acesso.Usuario = Depends(_pessoa)):
    return {"ok": True, "usuario": u.publico(), "papeis": acesso.PAPEIS}


class Evento(BaseModel):
    """Formato do apusers (POST /v1/service/events), repassado sem tradução."""
    type: Literal["tela", "acao", "evento"]
    name: str = Field(..., min_length=1, max_length=191)
    detail: str | None = Field(None, max_length=500)
    duration_ms: int | None = Field(None, ge=0, le=30 * 86400 * 1000)
    started_at: str | None = None
    ended_at: str | None = None
    metadata: dict[str, Any] | None = None


class Presenca(BaseModel):
    screen: str | None = Field(None, max_length=191)
    activity: str | None = Field(None, max_length=500)
    status: Literal["ativo", "ocioso", "saiu"] = "ativo"


class Atividade(BaseModel):
    events: list[Evento] = Field(default_factory=list, max_length=500)
    presence: Presenca | None = None


@router.post("/api/atividade")
async def atividade(corpo: Atividade, u: acesso.Usuario = Depends(_pessoa)):
    """O app/web decide o que mede (nome da tela, ação) e manda no formato do apusers; a API só põe
    o id da pessoa e a origem (app/web) e repassa em segundo plano."""
    acesso.repassar_eventos(u, [e.model_dump(exclude_none=True) for e in corpo.events])
    if corpo.presence:
        acesso.presenca(u, corpo.presence.screen, corpo.presence.activity, corpo.presence.status)
    return {"ok": True, "recebidos": len(corpo.events)}
