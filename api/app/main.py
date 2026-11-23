"""
main.py
=======
API de sessões da Receita Federal (gerenciador de sessões para o time interno).

Cada certificado tem VÁRIAS sessões (padrão 5). Uma sessão é o par certificado + número.

Fluxo:
  1. O operador loga cada sessão de cada certificado pelo app desktop, que envia
     cookies + storage do login:                    POST /api/sessions/{cert}/{n}/cookies
  2. O app/web mostra o status de todas:             GET  /api/sessions
     e pode verificar agora (abre a página):         POST /api/sessions/status · .../{cert}/status · .../{cert}/{n}/status
  3. As automações reservam uma sessão livre:        POST /api/reservas               → token + cookies
     usam à vontade (status "busy" = ocupada),       POST /api/reservas/{token}/renovar
     e concluem (volta a "active"):                  POST /api/reservas/{token}/concluir
  4. O session renewer (keepalive) abre a página com cada sessão ativa e livre de tempos em tempos.
     Se não conseguir entrar, ela fica "inactive" até alguém logar de novo.

Sessões Google (rotas_google.py, /api/google/...): sessões do navegador Google Chrome, sem certificado e
sem login, numa lista livre (até GOOGLE_MAX_SESSOES). Mesmo fluxo e mesmo formato de resposta; ficam em
módulos próprios (google_*.py) para não mexer nas sessões de certificado.

Quem chama (autorizacao.py):
  automações   header x-api-secret: pode tudo, como sempre
  app desktop  Authorization: Bearer <token do login central (apusers)>: conforme o papel
  web          cookie da interface web: conforme o papel; nunca recebe os cookies das sessões
Cada rota declara a ação que exige: Depends(exigir("ver" | "verificar" | "logar" | "usar" | ...)).
Ações de pessoas (app e web) são registradas no apusers pela própria rota (acesso.registrar_acao).
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import acesso, aplogs, certificados, config, cookies, logs, navegador, reservas, rotas_acesso, session_status, store, web
from . import google_reservas, google_store, rotas_google
from .autorizacao import AUTOMACAO, exigir, rotulo

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logs.configurar()                  # log técnico: memória (GET /api/logs) + DATA_DIR/logs/api.log
logger = logging.getLogger("api")

VERSAO   = "3.2.0"
# O app desktop confere estes recursos no /api/health para avisar quando a API está desatualizada
RECURSOS = ["login", "multi_sessoes", "reservas", "usar_sessao", "logs", "aplogs", "web", "login_central",
            "download_app", "sessoes_google"]


# ── Ciclo de vida ─────────────────────────────────────────────────────────────

async def _session_renewer():
    """Abre a página com cada sessão ativa e livre de tempos em tempos: mantém a sessão viva no
    servidor da Receita e marca como inativa a que caiu. Sessões ocupadas ficam de fora."""
    while True:
        await asyncio.sleep(config.KEEPALIVE_INTERVALO_S)
        try:
            chaves = session_status.chaves(so_ativas=True)
            resultado = await session_status.verificar_varias(
                chaves, ao_concluir=lambda c, _n, _r: reservas.entregar(c))
            caidas = [f"{session_status.nome(*k)}: {s.get('motivo')}" for k, s in resultado.items()
                      if s.get("status") == "inactive"]
            logger.info(f"[session renewer] {len(chaves)} sessão(ões) verificada(s), {len(caidas)} caiu(caíram)"
                        + (" | " + " | ".join(caidas) if caidas else ""))
        except Exception:
            logger.exception("[session renewer] falha na rodada")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not config.API_SECRET:
        raise RuntimeError("Defina a variável de ambiente API_SECRET (header x-api-secret).")
    store.preparar_diretorios()
    google_store.preparar_diretorios()
    await navegador.iniciar()
    reservas.iniciar()
    google_reservas.iniciar()
    total = len(certificados.todas_sessoes())
    logger.info(f"Navegador pronto | {len(certificados.listar())} certificados, {total} sessões | "
                f"verificação: {config.URL_AUTORIZACOES}")
    tarefa = asyncio.create_task(_session_renewer()) if config.KEEPALIVE_INTERVALO_S > 0 else None
    tarefa_google = asyncio.create_task(rotas_google.renewer()) if config.KEEPALIVE_INTERVALO_S > 0 else None
    aplogs.iniciar(VERSAO)          # heartbeat/logs para a aplogs (só com APLOGS_URL + APLOGS_KEY)
    papeis = asyncio.create_task(acesso.declarar_papeis())   # login central: confere a chave e declara os papéis
    try:
        yield
    finally:
        papeis.cancel()
        if tarefa:
            tarefa.cancel()
        if tarefa_google:
            tarefa_google.cancel()
        await acesso.encerrar()     # manda a atividade que ainda está na fila
        await reservas.encerrar()
        await google_reservas.encerrar()
        await aplogs.encerrar()     # avisa a aplogs que foi desligamento normal (não queda)
        await navegador.encerrar()


app = FastAPI(title="Receita Sessions API", version=VERSAO, lifespan=lifespan)


@app.middleware("http")
async def _ip_da_vps(request: Request, call_next):
    """O app, a web e as automações (aprap) chamam a API pelo IP da VPS (http://192.168.1.xxx:3068): esse IP
    vai no heartbeat da aplogs quando o APLOGS_IP não está no .env (dentro do Docker não dá para descobrir)."""
    aplogs.anotar_host(request.headers.get("host"))
    return await call_next(request)


@app.exception_handler(HTTPException)
async def _http_erro(_req: Request, exc: HTTPException):
    """{"ok": false, "error": "<mensagem>"} — com "codigo" estável quando o erro vem do login central."""
    if isinstance(exc.detail, dict) and "mensagem" in exc.detail:
        extra = {k: v for k, v in exc.detail.items() if k != "mensagem"}
        return JSONResponse({"ok": False, "error": exc.detail["mensagem"], **extra}, status_code=exc.status_code)
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)


app.include_router(web.router)          # interface web: / e /web/... (entrada pelo login central)
app.include_router(rotas_acesso.router) # app desktop: /api/auth/..., /api/eu, /api/atividade
app.include_router(rotas_google.router) # sessões Google: /api/google/sessoes/..., /api/google/reservas/...


# ── Helpers ───────────────────────────────────────────────────────────────────

def _certificado(chave: str) -> dict:
    cert = certificados.obter(chave)
    if not cert:
        raise HTTPException(404, f"Certificado '{chave}' não encontrado (use o id, o CNPJ ou o profile_key)")
    return cert


def _sessao(chave: str, n: int) -> tuple[dict, int]:
    cert = _certificado(chave)
    if n not in certificados.numeros_sessoes(cert):
        raise HTTPException(404, f"O certificado {cert['nome']} tem as sessões 1 a {certificados.total_sessoes(cert)}")
    return cert, n


def _status_exibido(cert_id: int, n: int, sessao: dict) -> str:
    st = sessao.get("status") or "sem_login"
    if st == "active" and not session_status.tem_login(sessao):
        return "sem_login"
    return st


def _resumo(cert: dict, sessao: dict, com_certificado: bool = True) -> dict:
    """Sessão sem cookies/storage: o que o app, a web e as automações precisam ver."""
    n = int(sessao.get("sessao") or 1)
    status = _status_exibido(cert["id"], n, sessao)
    verificando = session_status.em_verificacao(cert["id"], n)
    r = {
        "sessao":         n,
        "chave":          f"{cert['id']}-{n}",
        "status":         status,
        "ativa":          status == "active",
        "ocupada":        status == "busy",
        "livre":          status == "active" and not verificando,
        "verificando":    verificando,
        "motivo":         sessao.get("motivo"),
        "logged_in_at":   sessao.get("logged_in_at"),
        "last_check_at":  sessao.get("last_check_at"),
        "titular_cnpj":   certificados.formatar_documento(sessao["titular_cnpj"]) if sessao.get("titular_cnpj") else None,
        "ultimo_erro":    sessao.get("ultimo_erro"),
        "reserva":        reservas.publica(sessao.get("reserva")) if status == "busy" else None,
        "usos":           int(sessao.get("usos") or 0),
        "ultimo_uso":     sessao.get("ultimo_uso"),
        "ultima_reserva": sessao.get("ultima_reserva"),
    }
    if com_certificado:
        r = {"certificado": certificados.identificacao(cert), **r}
    return r


def _bloco_certificado(cert: dict) -> dict:
    sessoes = [_resumo(cert, store.ler(cert["id"], n), com_certificado=False)
               for n in certificados.numeros_sessoes(cert)]
    return {"certificado": certificados.identificacao(cert), "contagem": reservas.contagem(cert),
            "esperando": reservas.fila_de_espera(cert["id"]), "sessoes": sessoes}


def _totais(blocos: list[dict]) -> dict:
    t = {"total": 0, "livres": 0, "ocupadas": 0, "verificando": 0, "inativas": 0, "sem_login": 0, "esperando": 0}
    for b in blocos:
        for k in t:
            t[k] += b["contagem"].get(k, 0)
    return t


def _lista(certs: list[dict]) -> dict:
    blocos = [_bloco_certificado(c) for c in certs]
    return {"ok": True, "totais": _totais(blocos), "certificados": blocos}


def _credenciais(sessao: dict) -> dict:
    return {
        "url":             config.URL_PORTAL,
        "url_verificacao": config.URL_AUTORIZACOES,
        "cookies":         sessao.get("cookies") or [],
        "origin":          sessao.get("origin"),
        "local_storage":   sessao.get("local_storage") or {},
        "session_storage": sessao.get("session_storage") or {},
        "user_agent":      sessao.get("user_agent"),
    }


def _quem(request: Request, padrao: str = "app") -> str:
    return rotulo(request, padrao)


def _nome_sessao(cert: dict, n: int) -> str:
    return f"{cert['id']}. {cert['nome']} · sessão {n}"


# ── Rotas: geral ──────────────────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"ok": True, "status": "online", "versao": VERSAO, "recursos": RECURSOS, "timestamp": store.agora_iso(),
            "sessoes_por_certificado": config.SESSOES_POR_CERTIFICADO, "aplogs": aplogs.situacao(),
            "sessoes_google": {"limite": config.GOOGLE_MAX_SESSOES, "url": config.URL_SESSOES_GOOGLE},
            "login_central": {"configurado": acesso.configurado()}}


@app.get("/api/logs", dependencies=[Depends(exigir("ver"))])
async def ver_logs(desde: int = 0, nivel: str = "DEBUG", modulo: str | None = None, q: str | None = None,
                   limite: int = 1000):
    """Log técnico de tudo que roda na API. nivel = mínimo (DEBUG, INFO, WARNING, ERROR)."""
    return {"ok": True, "ultimo": logs.ultimo_seq(), "modulos": logs.modulos(),
            "logs": logs.consultar(desde, nivel, modulo, q, min(limite, 5000))}


@app.get("/api/certificados", dependencies=[Depends(exigir("ver"))])
async def listar_certificados():
    certs = [certificados.identificacao(c) for c in certificados.listar()]
    return {"ok": True, "total": len(certs), "certificados": certs}


# ── Rotas: sessões ────────────────────────────────────────────────────────────

@app.get("/api/sessions", dependencies=[Depends(exigir("ver"))])
async def listar_sessions():
    """Status salvo de todas as sessões, agrupadas por certificado (não abre a página)."""
    return _lista(certificados.listar())


@app.post("/api/sessions/status")
async def verificar_todas(ator=Depends(exigir("verificar"))):
    """Verifica agora todas as sessões com login que não estão ocupadas."""
    await session_status.verificar_varias(session_status.chaves(), ao_concluir=lambda c, _n, _r: reservas.entregar(c))
    lista = _lista(certificados.listar())
    acesso.registrar_acao(ator, "verificar_todas", None, resultado=lista["totais"])
    return lista


@app.get("/api/sessions/{chave}", dependencies=[Depends(exigir("ver"))])
async def sessions_do_certificado(chave: str):
    return {"ok": True, **_bloco_certificado(_certificado(chave))}


@app.post("/api/sessions/{chave}/status")
async def verificar_certificado(chave: str, ator=Depends(exigir("verificar"))):
    """Verifica agora todas as sessões do certificado (menos as ocupadas)."""
    cert = _certificado(chave)
    await session_status.verificar_varias(session_status.chaves(cert), ao_concluir=lambda c, _n, _r: reservas.entregar(c))
    bloco = _bloco_certificado(cert)
    acesso.registrar_acao(ator, "verificar_certificado", f"{cert['id']}. {cert['nome']}", certificado=cert["id"],
                          resultado=bloco["contagem"])
    return {"ok": True, **bloco}


@app.get("/api/sessions/{chave}/{n}", dependencies=[Depends(exigir("ver"))])
async def obter_session(chave: str, n: int):
    cert, n = _sessao(chave, n)
    return {"ok": True, **_resumo(cert, store.ler(cert["id"], n))}


@app.post("/api/sessions/{chave}/{n}/status")
async def verificar_session(chave: str, n: int, ator=Depends(exigir("verificar"))):
    """Abre a página com a sessão e diz se está ativa (tem CNPJ em 'Recebidas').
    Sessão ocupada não é verificada (409): quem está com ela é quem a usa."""
    cert, n = _sessao(chave, n)
    if store.ler(cert["id"], n).get("status") == "busy":
        raise HTTPException(409, f"A sessão {n} de {cert['nome']} está ocupada: não é verificada enquanto está em uso")
    sessao = await session_status.verificar(cert["id"], n)
    reservas.entregar(cert["id"])
    resumo = _resumo(cert, sessao)
    acesso.registrar_acao(ator, "verificar_sessao", _nome_sessao(cert, n), certificado=cert["id"], sessao=n,
                          resultado=resumo["status"])
    return {"ok": True, **resumo}


class LoginEnviado(BaseModel):
    cookies:         list[dict[str, Any]] = Field(..., min_length=1)
    origin:          str | None = None              # ex.: https://servicos.receitafederal.gov.br
    local_storage:   dict[str, Any] | None = None
    session_storage: dict[str, Any] | None = None
    user_agent:      str | None = None
    titular_cnpj:    str | None = None              # CNPJ que o app leu no cabeçalho da página
    url:             str | None = None
    verificar:       bool = True                    # já abre a página e devolve o status


@app.post("/api/sessions/{chave}/{n}/cookies")
async def receber_login(chave: str, n: int, corpo: LoginEnviado, request: Request, ator=Depends(exigir("logar"))):
    """Recebe o login feito no app desktop e salva como a sessão n do certificado."""
    cert, n = _sessao(chave, n)
    atual = store.ler(cert["id"], n)
    if atual.get("status") == "busy":
        cliente = (atual.get("reserva") or {}).get("cliente")
        raise HTTPException(409, f"A sessão {n} de {cert['nome']} está ocupada por '{cliente}'. "
                                 f"Espere concluir (ou libere) antes de logar de novo nela.")
    lista = cookies.normalizar(corpo.cookies)
    if not lista:
        raise HTTPException(400, "Nenhum cookie válido (esperado: name/value/domain ou nome/valor/dominio)")

    titular = certificados.so_digitos(corpo.titular_cnpj) or None
    esperado = certificados.so_digitos(cert.get("cnpj"))
    if titular and esperado and titular != esperado:
        raise HTTPException(409, f"O login enviado é do CNPJ {certificados.formatar_documento(titular)}, "
                                 f"mas o certificado {cert['nome']} é {certificados.formatar_documento(esperado)}")

    sessao = {
        "id":              cert["id"],
        "sessao":          n,
        "status":          "active",
        "motivo":          "login recebido — ainda não verificado",
        "logged_in_at":    store.agora_iso(),
        "last_check_at":   None,
        "cookies":         lista,
        "origin":          corpo.origin,
        "local_storage":   {k: str(v) for k, v in (corpo.local_storage or {}).items()},
        "session_storage": {k: str(v) for k, v in (corpo.session_storage or {}).items()},
        "user_agent":      corpo.user_agent,
        "titular_cnpj":    titular,
        "login_url":       corpo.url,
        "usos":            atual.get("usos") or 0,
        "ultimo_uso":      atual.get("ultimo_uso"),
        "ultima_reserva":  atual.get("ultima_reserva"),
    }
    store.gravar(cert["id"], n, sessao)
    logger.info(f"[{session_status.nome(cert['id'], n)}] login recebido de {_quem(request)} | {len(lista)} cookies")

    if corpo.verificar:
        sessao = await session_status.verificar(cert["id"], n)
    reservas.entregar(cert["id"])
    resumo = _resumo(cert, sessao)
    acesso.registrar_acao(ator, "logar_sessao", _nome_sessao(cert, n), certificado=cert["id"], sessao=n,
                          resultado=resumo["status"])
    return {"ok": True, "total_cookies": len(lista), **resumo}


@app.delete("/api/sessions/{chave}/{n}")
async def apagar_login(chave: str, n: int, request: Request, ator=Depends(exigir("apagar"))):
    """Apaga o login salvo da sessão (ela volta para "sem login"). Não apaga sessão ocupada."""
    cert, n = _sessao(chave, n)
    if store.ler(cert["id"], n).get("status") == "busy":
        raise HTTPException(409, f"A sessão {n} de {cert['nome']} está ocupada: libere antes de apagar")
    store.apagar(cert["id"], n)
    logger.info(f"[{session_status.nome(cert['id'], n)}] login apagado por {_quem(request)}")
    acesso.registrar_acao(ator, "apagar_login", _nome_sessao(cert, n), certificado=cert["id"], sessao=n)
    return {"ok": True, **_resumo(cert, store.ler(cert["id"], n))}


@app.post("/api/sessions/{chave}/{n}/liberar")
async def liberar_session(chave: str, n: int, request: Request, ator=Depends(exigir("liberar"))):
    """Tira a reserva de uma sessão ocupada (automação travada). A sessão é verificada antes de
    voltar a ser entregue. Quem estava com ela perde o token."""
    cert, n = _sessao(chave, n)
    cliente = (store.ler(cert["id"], n).get("reserva") or {}).get("cliente")
    try:
        sessao = reservas.liberar(cert["id"], n, _quem(request))
    except reservas.Indisponivel as e:
        raise HTTPException(409, str(e))
    acesso.registrar_acao(ator, "liberar_sessao", _nome_sessao(cert, n), certificado=cert["id"], sessao=n,
                          estava_com=cliente)
    return {"ok": True, **_resumo(cert, sessao)}


@app.get("/api/sessions/{chave}/{n}/credenciais")
async def credenciais(chave: str, n: int, ator=Depends(exigir("credenciais", web_pode=False))):
    """Sessão completa (cookies + storage + user agent) SEM reservar. Para inspeção pelo time;
    automações devem usar POST /api/reservas. x-api-secret ou papel gestor no app (nunca pela web)."""
    cert, n = _sessao(chave, n)
    sessao = store.ler(cert["id"], n)
    if not session_status.tem_login(sessao):
        raise HTTPException(409, f"A sessão {n} de {cert['nome']} ainda não tem login salvo")
    acesso.registrar_acao(ator, "ver_credenciais", _nome_sessao(cert, n), certificado=cert["id"], sessao=n)
    return {"ok": True, **_resumo(cert, sessao), **_credenciais(sessao)}


@app.get("/api/sessions/{chave}/{n}/html", dependencies=[Depends(exigir("ver"))], response_class=HTMLResponse)
async def html(chave: str, n: int):
    """HTML da última verificação (para depurar os seletores)."""
    cert, n = _sessao(chave, n)
    conteudo = store.ler_html(cert["id"], n)
    if conteudo is None:
        raise HTTPException(404, "Nenhuma verificação feita ainda para esta sessão")
    return HTMLResponse(conteudo)


# ── Rotas: reservas (fila de sessões) ─────────────────────────────────────────

class PedidoReserva(BaseModel):
    certificado: str                       # id, CNPJ ou profile_key
    cliente:     str                       # quem está pedindo (nome da automação)
    duracao_s:   int | None = None         # padrão RESERVA_DURACAO_S; máximo RESERVA_MAX_S
    esperar_s:   int = 0                   # sem sessão livre: espera na fila até isso (máx. RESERVA_ESPERA_MAX_S)
    sessao:      int | None = None         # uma sessão específica (sem fila de espera)


def _resposta_reserva(cert: dict, sessao: dict, extra: dict | None = None) -> dict:
    reserva = sessao.get("reserva") or {}
    return {
        "ok":          True,
        "token":       reserva.get("token"),
        "certificado": certificados.identificacao(cert),
        "sessao":      sessao.get("sessao"),
        "cliente":     reserva.get("cliente"),
        "inicio":      reserva.get("inicio"),
        "expira_em":   reserva.get("expira_em"),
        "duracao_s":   reserva.get("duracao_s"),
        **(extra or {}),
        **_credenciais(sessao),
    }


@app.post("/api/reservas", status_code=201)
async def reservar(pedido: PedidoReserva, ator=Depends(exigir("usar", web_pode=False))):
    """Reserva ("gruda em") uma sessão livre do certificado. Volta o token da reserva e os
    cookies/storage para usar. Sem sessão livre: 409 (ou espera na fila com esperar_s).
    Pelo app ("Usar sessão"), o nome da pessoa vai na frente do cliente: não dá para se passar por outro."""
    cert = _certificado(pedido.certificado)
    if pedido.sessao is not None:
        _sessao(str(cert["id"]), pedido.sessao)
    cliente = pedido.cliente if ator is AUTOMACAO else f"{ator.nome} ({pedido.cliente})"
    try:
        sessao, esperou = await reservas.reservar(cert, cliente, pedido.duracao_s, pedido.esperar_s,
                                                  pedido.sessao)
    except reservas.Indisponivel as e:
        raise HTTPException(409, str(e))
    acesso.registrar_acao(ator, "usar_sessao", _nome_sessao(cert, sessao.get("sessao")), certificado=cert["id"],
                          sessao=sessao.get("sessao"))
    return _resposta_reserva(cert, sessao, {"esperou_s": round(esperou, 1)})


@app.get("/api/reservas", dependencies=[Depends(exigir("ver"))])
async def listar_reservas():
    """Por certificado: sessões livres/ocupadas, reservas em andamento (sem token) e fila de espera."""
    certs = reservas.visao_geral()
    totais = {"ocupadas": sum(c["contagem"]["ocupadas"] for c in certs),
              "livres": sum(c["contagem"]["livres"] for c in certs),
              "esperando": sum(c["contagem"]["esperando"] for c in certs)}
    return {"ok": True, "totais": totais, "certificados": certs}


def _por_token(token: str):
    try:
        return reservas.achar(token)
    except reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))


@app.get("/api/reservas/{token}", dependencies=[Depends(exigir("usar", web_pode=False))])
async def obter_reserva(token: str):
    cid, _n, sessao = _por_token(token)
    return _resposta_reserva(certificados.obter(cid), sessao)


class Renovacao(BaseModel):
    duracao_s: int | None = None           # novo prazo a partir de agora (padrão: o mesmo do pedido)


@app.post("/api/reservas/{token}/renovar", dependencies=[Depends(exigir("usar", web_pode=False))])
async def renovar_reserva(token: str, corpo: Renovacao | None = None):
    try:
        cid, _n, sessao = reservas.renovar(token, (corpo or Renovacao()).duracao_s)
    except reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))
    reserva = sessao["reserva"]
    return {"ok": True, "certificado": certificados.identificacao(certificados.obter(cid)),
            "sessao": sessao["sessao"], "expira_em": reserva["expira_em"], "duracao_s": reserva["duracao_s"]}


class Conclusao(BaseModel):
    invalida:        bool = False                   # True = a sessão não funcionou (vai para inativa)
    motivo:          str | None = None
    cookies:         list[dict[str, Any]] | None = None   # cookies atualizados durante o uso (opcional)
    local_storage:   dict[str, Any] | None = None
    session_storage: dict[str, Any] | None = None


@app.post("/api/reservas/{token}/concluir")
async def concluir_reserva(token: str, corpo: Conclusao | None = None, ator=Depends(exigir("usar", web_pode=False))):
    """A automação terminou: a sessão volta a ficar ativa e livre (ou inativa, com invalida=true)."""
    corpo = corpo or Conclusao()
    try:
        cid, n, sessao = reservas.concluir(token, corpo.invalida, corpo.motivo, corpo.model_dump())
    except reservas.NaoEncontrada as e:
        raise HTTPException(404, str(e))
    cert = certificados.obter(cid)
    acesso.registrar_acao(ator, "devolver_sessao", _nome_sessao(cert, n), certificado=cid, sessao=n,
                          invalida=corpo.invalida)
    return {"ok": True, **_resumo(cert, sessao)}
