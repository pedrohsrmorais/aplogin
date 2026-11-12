"""
main.py
=======
API de sessões da Receita Federal (página "Minhas Autorizações de Acesso").

Fluxo:
  1. De manhã o operador loga nos 9 certificados pelo app desktop, que envia
     cookies + storage de cada login:              POST /api/sessions/{id}/cookies
  2. O app mostra quais sessões estão ativas:      GET  /api/sessions
     e pode verificar agora (abre a página):       POST /api/sessions/{id}/status · POST /api/sessions/status
  3. Consulta: "o CNPJ X existe em alguma base?"   GET  /api/cnpj/{cnpj}  (síncrona, um CNPJ)
     Em lote, assíncrona (fila):                   POST /api/cnpj/jobs · GET /api/cnpj/jobs
     Espelho de todos os CNPJs dos certificados:   GET  /api/cnpjs
  Lista "Recebidas" de um certificado:             GET  /api/sessions/{id}/recebidas

Toda rota (menos /api/health) exige o header x-api-secret.
"""

import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from . import aplogs, certificados, config, consulta, cookies, espelho, jobs, logs, navegador, session_status, store, web
from .rpa_proc import agendador as rpa_agendador
from .rpa_proc import rotas as rpa_rotas

logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
logs.configurar()                  # log técnico: memória (GET /api/logs) + DATA_DIR/logs/api.log
logger = logging.getLogger("api")


# ── Ciclo de vida ─────────────────────────────────────────────────────────────

async def _keepalive():
    """Abre a página com cada sessão ativa de tempos em tempos: mantém a sessão viva
    no servidor da Receita e detecta cedo as que caíram."""
    while True:
        await asyncio.sleep(config.KEEPALIVE_INTERVALO_S)
        try:
            resultado = await session_status.verificar_todas(so_ativas=True)
            if resultado:
                logger.info("[keepalive] " + " | ".join(f"{i}: {s.get('status')}" for i, s in resultado.items()))
        except Exception:
            logger.exception("[keepalive] falha na rodada")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if not config.API_SECRET:
        raise RuntimeError("Defina a variável de ambiente API_SECRET (header x-api-secret).")
    store.preparar_diretorios()
    await navegador.iniciar()
    jobs.iniciar()
    rpa_agendador.iniciar()        # RPA Proc: fluxo à parte (navegador e dados próprios)
    logger.info(f"Navegador pronto | {len(certificados.listar())} certificados | página: {config.URL_AUTORIZACOES}")
    tarefa = asyncio.create_task(_keepalive()) if config.KEEPALIVE_INTERVALO_S > 0 else None
    aplogs.iniciar(VERSAO)          # heartbeat/logs/jobs para a aplogs (só com APLOGS_URL + APLOGS_KEY)
    try:
        yield
    finally:
        if tarefa:
            tarefa.cancel()
        await jobs.encerrar()
        await rpa_agendador.encerrar()
        await aplogs.encerrar()     # avisa a aplogs que foi desligamento normal (não queda)
        await navegador.encerrar()


VERSAO   = "2.9.0"
# O app desktop confere estes recursos no /api/health para avisar quando a API está desatualizada
RECURSOS = ["login", "usar_sessao", "fila_cnpj", "espelho", "leituras", "rpa_proc", "logs", "aplogs", "web",
            "rpa_proc_desfazer", "rpa_proc_gravar_simulacao", "rpa_proc_consolidado", "rpa_proc_apenas_novos"]

app = FastAPI(title="Receita Sessions API", version=VERSAO, lifespan=lifespan)


@app.middleware("http")
async def _ip_da_vps(request: Request, call_next):
    """O app desktop e a web chamam a API pelo IP da VPS (http://192.168.1.xxx:3068): esse IP vai no
    heartbeat da aplogs quando o APLOGS_IP não está no .env (dentro do Docker não dá para descobrir)."""
    aplogs.anotar_host(request.headers.get("host"))
    return await call_next(request)


@app.exception_handler(HTTPException)
async def _http_erro(_req: Request, exc: HTTPException):
    return JSONResponse({"ok": False, "error": exc.detail}, status_code=exc.status_code)


def autenticar_app(x_api_secret: str | None = Header(default=None)):
    """Só o app desktop / integrações (x-api-secret). Usado nas rotas que entregam cookies das sessões."""
    if not x_api_secret:
        raise HTTPException(401, "Header 'x-api-secret' ausente")
    if not hmac.compare_digest(x_api_secret, config.API_SECRET):
        raise HTTPException(401, "Secret inválido")


def autenticar(request: Request, x_api_secret: str | None = Header(default=None)):
    """App desktop (x-api-secret) OU interface web (cookie de sessão de /web/entrar).
    Pela web, pedidos que mudam algo exigem também o header X-Web: 1 (proteção contra CSRF)."""
    if x_api_secret:
        return autenticar_app(x_api_secret)
    nome = web.usuario(request)
    if not nome:
        raise HTTPException(401, "Header 'x-api-secret' ausente (ou sessão web expirada: entre de novo)")
    if request.method not in ("GET", "HEAD") and request.headers.get("x-web") != "1":
        raise HTTPException(403, "Pedido web sem o header X-Web")
    request.state.usuario_web = nome


app.include_router(rpa_rotas.router, dependencies=[Depends(autenticar)])
app.include_router(web.router)          # interface web: / e /web/... (entrada pelo SECRET_LOGIN)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _certificado(chave: str) -> dict:
    cert = certificados.obter(chave)
    if not cert:
        raise HTTPException(404, f"Certificado '{chave}' não encontrado (use id 1–9, CNPJ ou profile_key)")
    return cert


def _resumo(cert: dict, sessao: dict) -> dict:
    """Sessão sem cookies/storage: o que o app e os clientes precisam ver."""
    return {
        "certificado":     certificados.identificacao(cert),
        "status":          sessao.get("status", "sem_login"),
        "ativa":           sessao.get("status") == "active",
        "motivo":          sessao.get("motivo"),
        "logged_in_at":    sessao.get("logged_in_at"),
        "last_check_at":   sessao.get("last_check_at"),
        "total_recebidas": sessao.get("total_recebidas", 0),
        "titular_cnpj":    certificados.formatar_documento(sessao["titular_cnpj"]) if sessao.get("titular_cnpj") else None,
        "ultimo_erro":     sessao.get("ultimo_erro"),
    }


# ── Rotas ─────────────────────────────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"ok": True, "status": "online", "versao": VERSAO, "recursos": RECURSOS, "timestamp": store.agora_iso(),
            "aplogs": aplogs.situacao()}


@app.get("/api/logs", dependencies=[Depends(autenticar)])
async def ver_logs(desde: int = 0, nivel: str = "DEBUG", modulo: str | None = None, q: str | None = None,
                   limite: int = 1000):
    """Log técnico de tudo que roda na API (sub-aba Logs do app). nivel = mínimo (DEBUG, INFO, WARNING, ERROR)."""
    return {"ok": True, "ultimo": logs.ultimo_seq(), "modulos": logs.modulos(),
            "logs": logs.consultar(desde, nivel, modulo, q, min(limite, 5000))}


@app.get("/api/certificados", dependencies=[Depends(autenticar)])
async def listar_certificados():
    certs = [certificados.identificacao(c) for c in certificados.listar()]
    return {"ok": True, "total": len(certs), "certificados": certs}


@app.get("/api/sessions", dependencies=[Depends(autenticar)])
async def listar_sessions():
    """Status salvo de cada sessão (não abre a página — para isso use POST .../status)."""
    sessoes = [_resumo(c, store.ler(c["id"])) for c in certificados.listar()]
    return {"ok": True, "total": len(sessoes), "ativas": sum(s["ativa"] for s in sessoes), "sessions": sessoes}


@app.post("/api/sessions/status", dependencies=[Depends(autenticar)])
async def verificar_todas():
    resultado = await session_status.verificar_todas()
    sessoes = [_resumo(certificados.obter(i), s) for i, s in resultado.items()]
    return {"ok": True, "total": len(sessoes), "ativas": sum(s["ativa"] for s in sessoes), "sessions": sessoes}


@app.get("/api/sessions/{chave}", dependencies=[Depends(autenticar)])
async def obter_session(chave: str):
    cert = _certificado(chave)
    return {"ok": True, **_resumo(cert, store.ler(cert["id"]))}


@app.post("/api/sessions/{chave}/status", dependencies=[Depends(autenticar)])
async def verificar_session(chave: str):
    """session_status: abre a página com a sessão e diz se está ativa (tem CNPJ em 'Recebidas')."""
    cert = _certificado(chave)
    sessao = await session_status.verificar(cert["id"])
    return {"ok": True, **_resumo(cert, sessao)}


class LoginEnviado(BaseModel):
    cookies:         list[dict[str, Any]] = Field(..., min_length=1)
    origin:          str | None = None              # ex.: https://servicos.receitafederal.gov.br
    local_storage:   dict[str, Any] | None = None
    session_storage: dict[str, Any] | None = None
    user_agent:      str | None = None
    titular_cnpj:    str | None = None              # CNPJ que o app leu no cabeçalho da página
    url:             str | None = None
    verificar:       bool = True                    # já abre a página e devolve o status


@app.post("/api/sessions/{chave}/cookies", dependencies=[Depends(autenticar)])
async def receber_login(chave: str, corpo: LoginEnviado):
    """Recebe o login feito no app desktop e salva como a sessão do certificado."""
    cert = _certificado(chave)
    lista = cookies.normalizar(corpo.cookies)
    if not lista:
        raise HTTPException(400, "Nenhum cookie válido (esperado: name/value/domain ou nome/valor/dominio)")

    titular = certificados.so_digitos(corpo.titular_cnpj) or None
    esperado = certificados.so_digitos(cert.get("cnpj"))
    if titular and esperado and titular != esperado:
        raise HTTPException(409, f"O login enviado é do CNPJ {certificados.formatar_documento(titular)}, "
                                 f"mas o certificado {cert['nome']} é {certificados.formatar_documento(esperado)}")

    agora = store.agora_iso()
    sessao = {
        "id":              cert["id"],
        "status":          "active",
        "motivo":          "login recebido — ainda não verificado",
        "logged_in_at":    agora,
        "last_check_at":   None,
        "cookies":         lista,
        "origin":          corpo.origin,
        "local_storage":   {k: str(v) for k, v in (corpo.local_storage or {}).items()},
        "session_storage": {k: str(v) for k, v in (corpo.session_storage or {}).items()},
        "user_agent":      corpo.user_agent,
        "titular_cnpj":    titular,
        "login_url":       corpo.url,
        "recebidas":       [],
        "total_recebidas": 0,
    }
    store.gravar(cert["id"], sessao)
    logger.info(f"[session {cert['id']} {cert['nome']}] login recebido | {len(lista)} cookies")

    if corpo.verificar:
        sessao = await session_status.verificar(cert["id"])
    return {"ok": True, "total_cookies": len(lista), **_resumo(cert, sessao)}


@app.get("/api/sessions/{chave}/recebidas", dependencies=[Depends(autenticar)])
async def recebidas(chave: str, atualizar: bool = True):
    """CNPJs/CPFs da aba 'Recebidas' do certificado. atualizar=false devolve a última leitura."""
    cert = _certificado(chave)
    sessao = await session_status.verificar(cert["id"]) if atualizar else store.ler(cert["id"])
    return {
        "ok":        sessao.get("status") == "active",
        **_resumo(cert, sessao),
        "recebidas": sessao.get("recebidas") or [],
    }


@app.get("/api/sessions/{chave}/credenciais", dependencies=[Depends(autenticar_app)])
async def credenciais(chave: str):
    """Sessão completa (cookies + storage + user agent) para o app abrir um Chrome já logado
    ("Usar sessão"). Dá acesso à conta do certificado: só com o x-api-secret."""
    cert = _certificado(chave)
    sessao = store.ler(cert["id"])
    if not session_status.tem_login(sessao):
        raise HTTPException(409, f"O certificado {cert['nome']} ainda não tem login salvo")
    return {
        "ok":              True,
        **_resumo(cert, sessao),
        "url":             config.URL_AUTORIZACOES,
        "cookies":         sessao.get("cookies") or [],
        "origin":          sessao.get("origin"),
        "local_storage":   sessao.get("local_storage") or {},
        "session_storage": sessao.get("session_storage") or {},
        "user_agent":      sessao.get("user_agent"),
    }


@app.get("/api/sessions/{chave}/html", dependencies=[Depends(autenticar)], response_class=HTMLResponse)
async def html(chave: str):
    """HTML da última leitura da página (para depurar os seletores)."""
    cert = _certificado(chave)
    conteudo = store.ler_html(cert["id"])
    if conteudo is None:
        raise HTTPException(404, "Nenhuma leitura feita ainda para este certificado")
    return HTMLResponse(conteudo)


class PedidoBusca(BaseModel):
    cnpjs:   list[str] = Field(..., min_length=1, max_length=5000)
    forcar:  bool = False          # True = lê os certificados de novo (não usa leitura anterior ao pedido)
    cliente: str | None = None     # quem pediu (aparece na fila)


@app.post("/api/cnpj/jobs", dependencies=[Depends(autenticar)], status_code=202)
async def criar_jobs(pedido: PedidoBusca):
    """Coloca cada CNPJ/CPF na fila de busca. Um job por documento; documento que já está
    na fila (com o mesmo ou mais forte 'forcar') reaproveita o job existente."""
    r = jobs.criar(pedido.cnpjs, pedido.forcar, pedido.cliente)
    return {"ok": True, **r, "contagem": jobs.contagem()}


class PedidoLeitura(BaseModel):
    sessoes: list[str] | None = None   # ids, CNPJs ou profile_keys; vazio/None = todos os certificados
    cliente: str | None = None


@app.post("/api/leituras", dependencies=[Depends(autenticar)], status_code=202)
async def criar_leituras(pedido: PedidoLeitura):
    """"Buscar todos os CNPJs": um job por certificado na fila, que relê a aba "Recebidas" inteira
    e atualiza o espelho (GET /api/cnpjs). Aparece na fila junto com as buscas de CNPJ."""
    ids = pedido.sessoes or [str(c["id"]) for c in certificados.listar()]
    r = jobs.criar_leituras(ids, pedido.cliente)
    return {"ok": True, **r, "contagem": jobs.contagem()}


@app.get("/api/cnpj/jobs", dependencies=[Depends(autenticar)])
async def listar_jobs(ids: str | None = None, limite: int = 300):
    """Fila em tempo real: rodando, na fila (com posição) e concluídos (mais recentes primeiro).
    ids=a,b,c devolve só esses jobs (na ordem pedida)."""
    lista = jobs.listar([i for i in (ids or "").split(",") if i] or None, limite)
    return {"ok": True, "contagem": jobs.contagem(), "workers": config.CONSULTA_WORKERS, "jobs": lista}


@app.delete("/api/cnpj/jobs/concluidos", dependencies=[Depends(autenticar)])
async def limpar_jobs():
    return {"ok": True, "removidos": jobs.limpar_concluidos(), "contagem": jobs.contagem()}


@app.get("/api/cnpj/jobs/{job_id}", dependencies=[Depends(autenticar)])
async def obter_job(job_id: str):
    job = jobs.obter(job_id)
    if not job:
        raise HTTPException(404, f"Job '{job_id}' não encontrado (a fila é zerada quando a API reinicia)")
    return {"ok": True, "job": job}


@app.get("/api/cnpjs", dependencies=[Depends(autenticar)])
async def listar_espelho(q: str | None = None, limite: int = 5000):
    """Espelho: todos os CNPJs/CPFs das abas "Recebidas" de todos os certificados (última leitura de
    cada um) + os procurados e não encontrados. q filtra por CNPJ (dígitos) ou nome."""
    linhas = espelho.montar(q)
    return {"ok": True, "total": len(linhas), "cnpjs": linhas[:limite]}


@app.get("/api/cnpj/{documento}", dependencies=[Depends(autenticar)])
async def consultar_cnpj(documento: str, forcar: bool = False):
    """Procura o CNPJ (ou CPF) nas autorizações recebidas de todos os certificados."""
    if len(certificados.so_digitos(documento)) not in (11, 14):
        raise HTTPException(400, "Informe um CNPJ (14 dígitos) ou CPF (11 dígitos)")
    return await consulta.consultar(documento, forcar=forcar)
