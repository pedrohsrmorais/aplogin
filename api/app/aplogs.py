"""
aplogs.py
=========
Integração com a aplogs (central de logs e monitoramento do grupo). Este serviço aparece lá
como "Sessões Receita (aplogin)" (APLOGS_NOME / APLOGS_SERVICO).

Liga sozinho quando APLOGS_URL e APLOGS_KEY estão no .env. O que é enviado:

  a cada 5 s           logs novos (do log técnico em memória, nível >= APLOGS_NIVEL_LOG)
  a cada INTERVALO     heartbeat: status + sessões (livres, ocupadas, inativas, sem login) no total e
                       por certificado, reservas em andamento e quem espera na fila
                       fila "reservas_sessoes" (esperando / ocupadas / livres)
                       problemas (envio de estado): certificados sem nenhuma sessão utilizável
                       (erro) e certificados com sessões inativas ou sem login (aviso)
                       sessões Google: resumo em dados.sessoes_google, fila "reservas_sessoes_google"
                       e o problema "google:sessoes" (aviso) quando há sessão Google inativa
  ao desligar          logs pendentes + heartbeat "parando" (a aplogs entende que não foi queda)

Chave da instância (em todo heartbeat): IP da VPS (APLOGS_IP; sem ele, o IP pelo qual chamaram a
API, e por último o IP local) + repositório (APLOGS_REPOSITORIO), branch e commit (GIT_BRANCH /
GIT_COMMIT do build). Vão nos campos da aplogs (host, repositorio, branch, commit) e juntos em
"chave" (no corpo e em dados.chave).

Nada aqui pode atrapalhar a API: os envios rodam numa thread, com timeout curto, e qualquer
falha só é anotada (uma vez) no log. Se a aplogs ficar fora, os logs esperam no buffer de
memória (logs.py) e vão quando ela voltar.
"""


import asyncio
import ipaddress
import json
import logging
import socket
import urllib.request
from datetime import datetime, timezone

from . import config, google_reservas, logs, reservas

logger = logging.getLogger("aplogs")

TICK_S = 5
MAX_LOGS_POR_ENVIO = 1000

_tarefa: asyncio.Task | None = None
_estado = {
    "versao": None,
    "iniciado_em": None,
    "ultimo_log": 0,           # seq do último log enviado
    "conectado": None,         # None = ainda não tentou
    "ultimo_envio": None,
    "ultimo_erro": None,
    "forcar_completo": False,  # manda heartbeat/problemas no próximo tick
    "ip_visto": None,          # IP pelo qual chamaram a API (cabeçalho Host)
}


# ── Identificação: IP da VPS + repositório ────────────────────────────────────

def _ip_valido(texto: str | None) -> str | None:
    try:
        ip = ipaddress.ip_address((texto or "").strip())
    except ValueError:
        return None
    return str(ip) if ip.version == 4 and not ip.is_loopback and not ip.is_unspecified else None


def anotar_host(host: str | None):
    """Middleware da API: guarda o IP do cabeçalho Host (ex.: '192.168.1.100:3068' → '192.168.1.100')."""
    ip = _ip_valido((host or "").rsplit(":", 1)[0].strip("[]")) if host else None
    if ip and ip != _estado["ip_visto"]:
        _estado["ip_visto"] = ip
        avisar_mudanca()


def _ip_local() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.168.1.1", 9))        # UDP: não manda nada, só escolhe a interface
            return _ip_valido(s.getsockname()[0])
    except OSError:
        return None


def ip_servidor() -> tuple[str | None, str]:
    """(ip, de onde veio): APLOGS_IP do .env > IP visto no Host das requisições > IP local."""
    if config.APLOGS_IP:
        return config.APLOGS_IP, "APLOGS_IP"
    if _estado["ip_visto"]:
        return _estado["ip_visto"], "host da requisição"
    return _ip_local(), "interface local"


def chave() -> dict:
    """O que identifica ESTA instância na aplogs: IP da VPS + repositório (+ branch/commit)."""
    ip, origem_ip = ip_servidor()
    return {"servico": config.APLOGS_SERVICO, "ip": ip, "ip_origem": origem_ip,
            "repositorio": config.APLOGS_REPOSITORIO or None, "branch": config.GIT_BRANCH,
            "commit": config.GIT_COMMIT[:12] if config.GIT_COMMIT else None, "hostname": socket.gethostname()}


def ativo() -> bool:
    return bool(config.APLOGS_URL and config.APLOGS_KEY)


def avisar_mudanca():
    """A aplogs recebe o heartbeat e os problemas em até TICK_S."""
    _estado["forcar_completo"] = True


def situacao() -> dict:
    """Para o /api/health."""
    return {"ativo": ativo(), "url": config.APLOGS_URL or None, "servico": config.APLOGS_SERVICO,
            "conectado": _estado["conectado"], "ultimo_envio": _estado["ultimo_envio"],
            "ultimo_erro": _estado["ultimo_erro"], "chave": chave()}


def _agora() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


# ── HTTP (síncrono, chamado numa thread) ──────────────────────────────────────

def _post(caminho: str, corpo: dict) -> bool:
    dados = json.dumps({"servico": config.APLOGS_SERVICO, "nome": config.APLOGS_NOME, **corpo},
                       ensure_ascii=False, default=str).encode("utf-8")
    req = urllib.request.Request(f"{config.APLOGS_URL}/api/ingest/{caminho}", data=dados, method="POST",
                                 headers={"Content-Type": "application/json", "x-api-key": config.APLOGS_KEY})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            r.read()
        if _estado["conectado"] is not True:
            logger.info(f"[aplogs] conectado a {config.APLOGS_URL} como '{config.APLOGS_SERVICO}'")
        _estado.update({"conectado": True, "ultimo_envio": _agora(), "ultimo_erro": None})
        return True
    except Exception as e:
        erro = f"{caminho}: {e}"
        if _estado["conectado"] is not False:      # avisa só na mudança, para não encher o log
            logger.warning(f"[aplogs] sem conexão com {config.APLOGS_URL} ({erro}). Tentando de novo em segundo plano.")
        _estado.update({"conectado": False, "ultimo_erro": erro})
        return False


# ── O que é enviado ───────────────────────────────────────────────────────────

def montar_heartbeat(status_override: str | None = None) -> dict:
    """Os campos simples de 'dados' aparecem no card da aplogs (os 8 primeiros, até 2 níveis)."""
    visao = reservas.visao_geral()
    tot = {k: sum(c["contagem"][k] for c in visao)
           for k in ("total", "livres", "ocupadas", "verificando", "inativas", "sem_login", "esperando")}
    sem_nenhuma = [c["certificado"]["nome"] for c in visao
                   if c["contagem"]["livres"] + c["contagem"]["ocupadas"] + c["contagem"]["verificando"] == 0]
    status = "ok"
    partes = [f"{tot['livres']} livre(s), {tot['ocupadas']} ocupada(s) de {tot['total']} sessões"]
    if tot["esperando"]:
        partes.append(f"{tot['esperando']} automação(ões) esperando sessão")
    if sem_nenhuma:
        status = "degradado"
        partes.append("sem sessão: " + ", ".join(sem_nenhuma))
    google = google_reservas.contagem()
    if google["total"]:
        partes.append(f"Google: {google['livres']} livre(s), {google['ocupadas']} ocupada(s) de {google['total']}")
    dados = {
        "sessoes": tot,
        "certificados": {c["certificado"]["nome"]: (f"{c['contagem']['livres']} livre(s), "
                                                    f"{c['contagem']['ocupadas']} ocupada(s), "
                                                    f"{c['contagem']['inativas'] + c['contagem']['sem_login']} fora")
                         for c in visao},
        "reservas": [{"certificado": c["certificado"]["nome"], **r} for c in visao for r in c["reservas"]],
        "esperando": [{"certificado": c["certificado"]["nome"], **e} for c in visao for e in c["esperando"]],
        "sessoes_google": google,
        "reservas_google": google_reservas.reservas_em_andamento(),
    }
    ident = chave()
    dados["chave"] = {"ip": ident["ip"], "repositorio": ident["repositorio"], "branch": ident["branch"],
                      "commit": ident["commit"]}
    return {
        "versao": _estado["versao"], "grupo": config.APLOGS_GRUPO,
        "host": ident["ip"] or ident["hostname"], "ambiente": config.APLOGS_AMBIENTE,
        "repositorio": ident["repositorio"], "branch": ident["branch"], "commit": config.GIT_COMMIT,
        "ip": ident["ip"], "chave": ident,
        "intervalo_s": config.APLOGS_INTERVALO_S,
        "iniciado_em": _estado["iniciado_em"],
        "descricao": "Gerenciador de sessões da Receita Federal: várias sessões por certificado, "
                     "reservadas pelas automações do time (fila de sessões).",
        "status": status_override or status,
        "mensagem": "desligamento normal" if status_override == "parando" else " · ".join(partes),
        "dados": dados,
    }


def montar_problemas() -> dict:
    """Envio de ESTADO: só os problemas que existem agora (a aplogs resolve os que sumirem)."""
    problemas = []
    for c in reservas.visao_geral():
        cert, k = c["certificado"], c["contagem"]
        fora = k["inativas"] + k["sem_login"]
        utilizaveis = k["livres"] + k["ocupadas"] + k["verificando"]
        if utilizaveis == 0:
            problemas.append({
                "chave": f"certificado:{cert['id']}", "severidade": "erro",
                "titulo": f"{cert['nome']}: nenhuma sessão utilizável",
                "descricao": f"As {k['total']} sessões estão inativas ou sem login "
                             f"({k['inativas']} inativa(s), {k['sem_login']} sem login). As automações não "
                             f"conseguem reservar. Faça o login no app (página Sessões Certificado).",
                "dados": {"certificado_id": cert["id"], **k},
            })
        elif fora:
            problemas.append({
                "chave": f"certificado:{cert['id']}", "severidade": "aviso",
                "titulo": f"{cert['nome']}: {fora} de {k['total']} sessões fora do ar",
                "descricao": f"{k['inativas']} inativa(s), {k['sem_login']} sem login. Faça o login delas no "
                             f"app (página Sessões Certificado).",
                "dados": {"certificado_id": cert["id"], **k},
            })
    g = google_reservas.contagem()
    if g["inativas"]:
        utilizaveis = g["livres"] + g["ocupadas"] + g["verificando"]
        problemas.append({
            "chave": "google:sessoes", "severidade": "aviso",
            "titulo": (f"Sessões Google: nenhuma utilizável ({g['inativas']} inativa(s))" if not utilizaveis
                       else f"Sessões Google: {g['inativas']} de {g['total']} inativa(s)"),
            "descricao": "Recrie (ou apague) as sessões Google inativas no app (página Sessões Google).",
            "dados": g,
        })
    return {"sincronizar": ["certificado:", "sessao:", "rpa_proc:", "google:"], "problemas": problemas}


def montar_filas() -> list[dict]:
    visao = reservas.visao_geral()
    return [{"nome": "reservas_sessoes",
             "pendentes": sum(c["contagem"]["esperando"] for c in visao),
             "rodando": sum(c["contagem"]["ocupadas"] for c in visao),
             "concluidos": 0, "erros": 0,
             "workers": sum(c["contagem"]["total"] for c in visao),
             "dados": {"descricao": "Automações esperando sessão (pendentes) e sessões reservadas (rodando)",
                       "livres": sum(c["contagem"]["livres"] for c in visao)}},
            _fila_google()]


def _fila_google() -> dict:
    g = google_reservas.contagem()
    return {"nome": "reservas_sessoes_google", "pendentes": g["esperando"], "rodando": g["ocupadas"],
            "concluidos": 0, "erros": 0, "workers": g["total"],
            "dados": {"descricao": "Automações esperando sessão Google (pendentes) e sessões Google reservadas "
                                   "(rodando)", "livres": g["livres"]}}


def montar_logs() -> list[dict]:
    lista = logs.consultar(_estado["ultimo_log"], config.APLOGS_NIVEL_LOG, None, None, MAX_LOGS_POR_ENVIO)
    return [{"ts": r["ts"], "nivel": r["nivel"], "modulo": r["modulo"], "mensagem": r["mensagem"],
             "exc": r.get("exc"), "seq": r["seq"],
             "contexto": {k: v for k, v in (("logger", r.get("logger")), ("anexo", r.get("anexo"))) if v}}
            for r in lista]


# ── Ciclos ────────────────────────────────────────────────────────────────────

# Os dados são MONTADOS no event loop (as reservas são mexidas por ele) e só o HTTP vai para uma thread.

def _enviar_rapido(lote: list[dict]):
    if lote:
        ultimo = lote[-1]["seq"]
        if _post("logs", {"logs": [{k: v for k, v in item.items() if k != "seq"} for item in lote]}):
            _estado["ultimo_log"] = ultimo


def _enviar_completo(heartbeat: dict, filas: list[dict], problemas: dict):
    if _post("heartbeat", heartbeat):
        _post("filas", {"filas": filas})
        _post("problemas", problemas)


async def ciclo_rapido():
    """Logs (a cada TICK_S)."""
    await asyncio.to_thread(_enviar_rapido, montar_logs())


async def ciclo_completo():
    """Heartbeat, filas e problemas (a cada APLOGS_INTERVALO_S)."""
    await asyncio.to_thread(_enviar_completo, montar_heartbeat(), montar_filas(), montar_problemas())


async def _loop():
    proximo = 0.0
    relogio = asyncio.get_running_loop().time
    while True:
        try:
            if relogio() >= proximo or _estado["forcar_completo"]:
                _estado["forcar_completo"] = False
                await ciclo_completo()
                proximo = relogio() + config.APLOGS_INTERVALO_S
            await ciclo_rapido()
        except Exception:
            logger.exception("[aplogs] falha no envio")
        await asyncio.sleep(TICK_S)


def iniciar(versao: str):
    global _tarefa
    _estado.update({"versao": versao, "iniciado_em": _agora()})
    if not ativo():
        logger.info("[aplogs] desligado (defina APLOGS_URL e APLOGS_KEY no .env para enviar à aplogs)")
        return
    logger.info(f"[aplogs] enviando para {config.APLOGS_URL} como '{config.APLOGS_NOME}' "
                f"(heartbeat a cada {config.APLOGS_INTERVALO_S}s, logs {config.APLOGS_NIVEL_LOG}+)")
    _tarefa = asyncio.create_task(_loop())


async def encerrar():
    """Desligamento normal: manda o que falta e avisa 'parando'."""
    global _tarefa
    if _tarefa:
        _tarefa.cancel()
        _tarefa = None
    if not ativo():
        return

    lote, heartbeat = montar_logs(), montar_heartbeat(status_override="parando")

    def final():
        _enviar_rapido(lote)
        _post("heartbeat", heartbeat)

    try:
        await asyncio.wait_for(asyncio.to_thread(final), 12)
    except Exception:
        pass
