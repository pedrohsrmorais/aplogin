"""
rotas_google.py
===============
Rotas das SESSÕES GOOGLE (/api/google/...): sessões do navegador Google Chrome, sem certificado e sem
login, capturadas pelo app desktop na página URL_SESSOES_GOOGLE (padrão: página inicial do portal da Receita).

Espelham as rotas das sessões de certificado, com o mesmo formato de resposta (o robô injeta a sessão
Google exatamente como injeta a de certificado: veja docs/injecao_sessoes.md):

  Sessões (app desktop / web / automações)
    GET    /api/google/sessoes                      lista + contagem + quem espera                (ver)
    POST   /api/google/sessoes                      app desktop envia uma captura NOVA (até 30)   (logar)
    POST   /api/google/sessoes/status               verifica agora todas as que não estão ocupadas (verificar)
    GET    /api/google/sessoes/{n}                  uma sessão                                     (ver)
    POST   /api/google/sessoes/{n}/cookies          recaptura na mesma sessão ("Recriar")          (logar)
    POST   /api/google/sessoes/{n}/status           verifica agora                                 (verificar)
    POST   /api/google/sessoes/{n}/liberar          tira a reserva de uma automação travada        (liberar)
    DELETE /api/google/sessoes/{n}                  apaga a sessão (libera o id)                   (apagar)
    GET    /api/google/sessoes/{n}/credenciais      cookies + storage SEM reservar (nunca pela web) (credenciais)
    GET    /api/google/sessoes/{n}/html             HTML da última verificação                     (ver)

  Reservas (automações: x-api-secret)
    POST   /api/google/reservas                     reserva uma sessão Google livre → token + cookies/storage
    GET    /api/google/reservas                     visão geral (reservas em andamento, sem token, e fila)
    GET    /api/google/reservas/{token}             a reserva (com os cookies de novo)
    POST   /api/google/reservas/{token}/renovar     novo prazo
    POST   /api/google/reservas/{token}/concluir    devolve (invalida=true → inativa)

Toda rota declara a ação que exige (Depends(exigir(...))), com as MESMAS ações/papéis das sessões de
certificado: nenhuma permissão nova no apusers.
"""

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from . import acesso, config, cookies, google_reservas, google_status, google_store
from .autorizacao import AUTOMACAO, exigir, rotulo

logger = logging.getLogger("sessoes_google")

router = APIRouter(prefix="/api/google")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _existente(n: int) -> dict:
    sessao = google_store.ler(n)
    if not sessao:
        raise HTTPException(404, f"A sessão Google {n} não existe")
    return sessao


def _resumo(sessao: dict) -> dict:
    """Sessão sem cookies/storage: o que o app, a web e as automações precisam ver."""
    n = int(sessao["sessao"])
    status = sessao.get("status") or "inactive"
    verificando = google_status.em_verificacao(n)
    return {
        "sessao":         n,
        "chave":          f"google-{n}",
        "status":         status,
        "ativa":          status == "active",
        "ocupada":        status == "busy",
        "livre":          status == "active" and not verificando,
        "verificando":    verificando,
        "motivo":         sessao.get("motivo"),
        "url":            google_status.url_da_sessao(sessao),
        "logged_in_at":   sessao.get("logged_in_at"),
        "capturada_por":  sessao.get("capturada_por"),
        "last_check_at":  sessao.get("last_check_at"),
        "ultimo_erro":    sessao.get("ultimo_erro"),
        "total_cookies":  len(sessao.get("cookies") or []),
        "reserva":        google_reservas.publica(sessao.get("reserva")) if status == "busy" else None,
        "usos":           int(sessao.get("usos") or 0),
        "ultimo_uso":     sessao.get("ultimo_uso"),
        "ultima_reserva": sessao.get("ultima_reserva"),
    }


def _lista() -> dict:
    return {"ok": True, "contagem": google_reservas.contagem(), "esperando": google_reservas.fila_de_espera(),
            "url_padrao": config.URL_SESSOES_GOOGLE, "limite": config.GOOGLE_MAX_SESSOES,
            "sessoes": [_resumo(s) for s in google_store.listar()]}


def _credenciais(sessao: dict) -> dict:
    """Os mesmos campos (e o mesmo formato) das sessões de certificado."""
    url = google_status.url_da_sessao(sessao)
    return {
        "url":             url,
        "url_verificacao": url,
        "cookies":         sessao.get("cookies") or [],
        "origin":          sessao.get("origin"),
        "local_storage":   sessao.get("local_storage") or {},
        "session_storage": sessao.get("session_storage") or {},
        "user_agent":      sessao.get("user_agent"),
    }


def _nome(n: int) -> str:
    return f"Google · sessão {n}"


def _ocupada(n: int, sessao: dict, o_que: str):
    if sessao.get("status") == "busy":
        cliente = (sessao.get("reserva") or {}).get("cliente")
        raise HTTPException(409, f"A sessão Google {n} está ocupada por '{cliente}': {o_que}")


# ── Sessões ───────────────────────────────────────────────────────────────────

@router.get("/sessoes", dependencies=[Depends(exigir("ver"))])
async def listar():
    """Todas as sessões Google (status salvo, não abre a página)."""
    return _lista()


class CapturaGoogle(BaseModel):
    cookies:         list[dict[str, Any]] = Field(..., min_length=1)
    origin:          str | None = None              # ex.: https://servicos.receitafederal.gov.br
    local_storage:   dict[str, Any] | None = None
    session_storage: dict[str, Any] | None = None
    user_agent:      str | None = None
    url:             str | None = None              # página onde foi capturada (a que o robô vai abrir)
    maquina:         str | None = None              # computador onde a pessoa capturou
    verificar:       bool = True                    # já abre a página e devolve o status


def _montar(n: int, corpo: CapturaGoogle, request: Request, anterior: dict | None) -> dict:
    lista = cookies.normalizar(corpo.cookies)
    if not lista:
        raise HTTPException(400, "Nenhum cookie válido (esperado: name/value/domain ou nome/valor/dominio)")
    anterior = anterior or {}
    return {
        "sessao":          n,
        "status":          "active",
        "motivo":          "captura recebida — ainda não verificada",
        "logged_in_at":    google_store.agora_iso(),
        "capturada_por":   " · ".join(x for x in (rotulo(request), (corpo.maquina or "").strip()[:80]) if x),
        "last_check_at":   None,
        "url":             (corpo.url or "").strip() or config.URL_SESSOES_GOOGLE,
        "cookies":         lista,
        "origin":          corpo.origin,
        "local_storage":   {k: str(v) for k, v in (corpo.local_storage or {}).items()},
        "session_storage": {k: str(v) for k, v in (corpo.session_storage or {}).items()},
        "user_agent":      corpo.user_agent,
        "usos":            anterior.get("usos") or 0,
        "ultimo_uso":      anterior.get("ultimo_uso"),
        "ultima_reserva":  anterior.get("ultima_reserva"),
    }


async def _salvar_e_verificar(n: int, sessao: dict, verificar: bool, request: Request) -> dict:
    google_store.gravar(n, sessao)
    logger.info(f"[{_nome(n)}] captura recebida de {rotulo(request)} | {len(sessao['cookies'])} cookies | {sessao['url']}")
    if verificar:
        sessao = await google_status.verificar(n) or sessao
    google_reservas.entregar()
    return sessao


_criando = asyncio.Lock()   # duas capturas ao mesmo tempo não pegam o mesmo id


@router.post("/sessoes", status_code=201)
async def criar(corpo: CapturaGoogle, request: Request, ator=Depends(exigir("logar"))):
    """Recebe uma captura NOVA do app desktop e cria a próxima sessão Google (menor id vago, até o limite)."""
    async with _criando:
        try:
            n = google_store.proximo_id()
        except google_store.Cheia as e:
            raise HTTPException(409, str(e))
        sessao = _montar(n, corpo, request, None)
        google_store.gravar(n, sessao)              # reserva o id antes de soltar o lock
    sessao = await _salvar_e_verificar(n, sessao, corpo.verificar, request)
    resumo = _resumo(sessao)
    acesso.registrar_acao(ator, "criar_sessao_google", _nome(n), sessao_google=n, resultado=resumo["status"])
    return {"ok": True, **resumo}


@router.post("/sessoes/status")
async def verificar_todas(ator=Depends(exigir("verificar"))):
    """Verifica agora todas as sessões Google que não estão ocupadas."""
    await google_status.verificar_varias(google_status.ids(), ao_concluir=lambda _n, _r: google_reservas.entregar())
    lista = _lista()
    acesso.registrar_acao(ator, "verificar_sessoes_google", None, resultado=lista["contagem"])
    return lista


@router.get("/sessoes/{n}", dependencies=[Depends(exigir("ver"))])
async def obter(n: int):
    return {"ok": True, **_resumo(_existente(n))}


@router.post("/sessoes/{n}/cookies")
async def recapturar(n: int, corpo: CapturaGoogle, request: Request, ator=Depends(exigir("logar"))):
    """Recaptura na mesma sessão Google (botão "Recriar" do app). Ocupada: 409."""
    anterior = _existente(n)
    _ocupada(n, anterior, "espere concluir (ou libere) antes de recriar.")
    sessao = await _salvar_e_verificar(n, _montar(n, corpo, request, anterior), corpo.verificar, request)
    resumo = _resumo(sessao)
    acesso.registrar_acao(ator, "recriar_sessao_google", _nome(n), sessao_google=n, resultado=resumo["status"])
    return {"ok": True, **resumo}


@router.post("/sessoes/{n}/status")
async def verificar(n: int, ator=Depends(exigir("verificar"))):
    """Abre a página com a sessão e diz se está ativa. Ocupada: 409."""
    _ocupada(n, _existente(n), "não é verificada enquanto está em uso.")
    sessao = await google_status.verificar(n) or _existente(n)     # apagada no meio: 404
    google_reservas.entregar()
    resumo = _resumo(sessao)
    acesso.registrar_acao(ator, "verificar_sessao_google", _nome(n), sessao_google=n, resultado=resumo["status"])
    return {"ok": True, **resumo}


@router.post("/sessoes/{n}/liberar")
async def liberar(n: int, request: Request, ator=Depends(exigir("liberar"))):
    """Tira a reserva de uma automação travada. A sessão é verificada antes de voltar."""
    cliente = (_existente(n).get("reserva") or {}).get("cliente")
    try:
        sessao = google_reservas.liberar(n, rotulo(request))
    except google_reservas.Indisponivel as e:
        raise HTTPException(409, str(e))
    acesso.registrar_acao(ator, "liberar_sessao_google", _nome(n), sessao_google=n, estava_com=cliente)
    return {"ok": True, **_resumo(sessao)}


@router.delete("/sessoes/{n}")
async def apagar(n: int, request: Request, ator=Depends(exigir("apagar"))):
    """Apaga a sessão Google (o id fica vago para a próxima captura). Ocupada: 409."""
    _ocupada(n, _existente(n), "libere antes de apagar.")
    google_store.apagar(n)
    logger.info(f"[{_nome(n)}] apagada por {rotulo(request)}")
    acesso.registrar_acao(ator, "apagar_sessao_google", _nome(n), sessao_google=n)
    return {"ok": True, "sessao": n, "apagada": True, "contagem": google_reservas.contagem()}


@router.get("/sessoes/{n}/credenciais")
async def credenciais(n: int, ator=Depends(exigir("credenciais", web_pode=False))):
    """Cookies + storage SEM reservar (inspeção pelo time). Automações devem usar POST /api/google/reservas."""
    sessao = _existente(n)
    acesso.registrar_acao(ator, "ver_credenciais_google", _nome(n), sessao_google=n)
    return {"ok": True, **_resumo(sessao), **_credenciais(sessao)}


@router.get("/sessoes/{n}/html", dependencies=[Depends(exigir("ver"))], response_class=HTMLResponse)
async def html(n: int):
    _existente(n)
    conteudo = google_store.ler_html(n)
    if conteudo is None:
        raise HTTPException(404, "Nenhuma verificação feita ainda para esta sessão Google")
    return HTMLResponse(conteudo)


# ── Reservas (automações) ─────────────────────────────────────────────────────

class PedidoReservaGoogle(BaseModel):
    cliente:   str                       # quem está pedindo (nome da automação)
    duracao_s: int | None = None         # padrão RESERVA_DURACAO_S; máximo RESERVA_MAX_S
    esperar_s: int = 0                   # sem sessão livre: espera na fila até isso (máx. RESERVA_ESPERA_MAX_S)
    sessao:    int | None = None         # uma sessão Google específica (sem fila de espera)


def _resposta_reserva(sessao: dict, extra: dict | None = None) -> dict:
    reserva = sessao.get("reserva") or {}
    return {
        "ok":        True,
        "token":     reserva.get("token"),
        "tipo":      "google",
        "sessao":    sessao.get("sessao"),
        "cliente":   reserva.get("cliente"),
        "inicio":    reserva.get("inicio"),
        "expira_em": reserva.get("expira_em"),
        "duracao_s": reserva.get("duracao_s"),
        **(extra or {}),
        **_credenciais(sessao),
    }


@router.post("/reservas", status_code=201)
async def reservar(pedido: PedidoReservaGoogle, ator=Depends(exigir("usar", web_pode=False))):
    """Reserva ("gruda em") uma sessão Google livre. Volta o token e os cookies/storage para usar.
    Sem sessão livre: 409 (ou espera na fila com esperar_s)."""
    if pedido.sessao is not None:
        _existente(pedido.sessao)
    cliente = pedido.cliente if ator is AUTOMACAO else f"{ator.nome} ({pedido.cliente})"
    try:
        sessao, esperou = await google_reservas.reservar(cliente, pedido.duracao_s, pedido.esperar_s, pedido.sessao)
    except google_reservas.Indisponivel as e:
        raise HTTPException(409, str(e))
    acesso.registrar_acao(ator, "usar_sessao_google", _nome(sessao["sessao"]), sessao_google=sessao["sessao"])
    return _resposta_reserva(sessao, {"esperou_s": round(esperou, 1)})


@router.get("/reservas", dependencies=[Depends(exigir("ver"))])
async def listar_reservas():
    c = google_reservas.contagem()
    return {"ok": True, "totais": {"ocupadas": c["ocupadas"], "livres": c["livres"], "esperando": c["esperando"]},
            "contagem": c, "reservas": google_reservas.reservas_em_andamento(),
            "esperando": google_reservas.fila_de_espera()}


def _por_token(token: str) -> tuple[int, dict]:
    try:
        return google_reservas.achar(token)
    except google_reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))


@router.get("/reservas/{token}", dependencies=[Depends(exigir("usar", web_pode=False))])
async def obter_reserva(token: str):
    _n, sessao = _por_token(token)
    return _resposta_reserva(sessao)


class RenovacaoGoogle(BaseModel):
    duracao_s: int | None = None


@router.post("/reservas/{token}/renovar", dependencies=[Depends(exigir("usar", web_pode=False))])
async def renovar_reserva(token: str, corpo: RenovacaoGoogle | None = None):
    try:
        n, sessao = google_reservas.renovar(token, (corpo or RenovacaoGoogle()).duracao_s)
    except google_reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))
    reserva = sessao["reserva"]
    return {"ok": True, "tipo": "google", "sessao": n, "expira_em": reserva["expira_em"],
            "duracao_s": reserva["duracao_s"]}


class ConclusaoGoogle(BaseModel):
    invalida:        bool = False
    motivo:          str | None = None
    cookies:         list[dict[str, Any]] | None = None
    local_storage:   dict[str, Any] | None = None
    session_storage: dict[str, Any] | None = None


@router.post("/reservas/{token}/concluir")
async def concluir_reserva(token: str, corpo: ConclusaoGoogle | None = None,
                           ator=Depends(exigir("usar", web_pode=False))):
    """A automação terminou: a sessão volta a ficar livre (ou inativa, com invalida=true)."""
    corpo = corpo or ConclusaoGoogle()
    try:
        n, sessao = google_reservas.concluir(token, corpo.invalida, corpo.motivo, corpo.model_dump())
    except google_reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))
    acesso.registrar_acao(ator, "devolver_sessao_google", _nome(n), sessao_google=n, invalida=corpo.invalida)
    return {"ok": True, **_resumo(sessao)}


# ── Session renewer das sessões Google ────────────────────────────────────────

async def renewer():
    """Como o das sessões de certificado: a cada KEEPALIVE_INTERVALO_S abre a página com cada sessão
    Google ativa e livre (renova os cookies e marca como inativa a que não abriu). Ocupadas ficam de fora."""
    while True:
        await asyncio.sleep(config.KEEPALIVE_INTERVALO_S)
        try:
            ids = google_status.ids(so_ativas=True)
            if not ids:
                continue
            resultado = await google_status.verificar_varias(ids, ao_concluir=lambda _n, _r: google_reservas.entregar())
            caidas = [f"{google_status.nome(n)}: {(s or {}).get('motivo')}" for n, s in resultado.items()
                      if (s or {}).get("status") == "inactive"]
            logger.info(f"[session renewer Google] {len(ids)} sessão(ões) verificada(s), {len(caidas)} caiu(caíram)"
                        + (" | " + " | ".join(caidas) if caidas else ""))
        except Exception:
            logger.exception("[session renewer Google] falha na rodada")
