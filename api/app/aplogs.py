"""
aplogs.py
=========
Integração com a aplogs (central de logs e monitoramento do grupo). Este serviço aparece lá
como "RPA Procurações Eletrônicas" (APLOGS_NOME / APLOGS_SERVICO).

Liga sozinho quando APLOGS_URL e APLOGS_KEY estão no .env. O que é enviado:

  a cada 5 s           logs novos (do log técnico em memória, nível >= APLOGS_NIVEL_LOG)
                       jobs que mudaram: execuções do RPA Proc (com progresso) e leituras de certificado
  a cada INTERVALO     heartbeat: status + a ROTINA do RPA Proc (ligado, modo, janela, intervalo,
                       fases, certificados, próxima execução, última execução), sessões ativas e fila
                       fila "busca_cnpj" (na fila / rodando / concluídos / erros)
                       problemas (envio de estado): sessões inativas, falhas do RPA Proc e da rotina
                       (agendador parado, execução agendada que não começou, certificados da rotina
                       sem sessão ativa)
  ao mudar a rotina    heartbeat + problemas na hora (≤ 5 s); a mudança, com quem mudou, vai nos logs
  ao desligar          logs pendentes + heartbeat "parando" (a aplogs entende que não foi queda)

Identificação (chave) em todo heartbeat: IP da VPS onde roda (APLOGS_IP; sem ele, o IP pelo qual
o app/web chamou a API, e por último o IP local) + repositório do GitHub (APLOGS_REPOSITORIO),
branch e commit (GIT_BRANCH / GIT_COMMIT, passados no build do Docker). Vão nos campos próprios da
aplogs (host, repositorio, branch, commit) e juntos em "chave" (no corpo e no começo de "dados").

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

from . import certificados, config, jobs, logs, store

logger = logging.getLogger("aplogs")

TICK_S = 5
MAX_LOGS_POR_ENVIO = 1000

_tarefa: asyncio.Task | None = None
_estado = {
    "versao": None,
    "iniciado_em": None,
    "ultimo_log": 0,           # seq do último log enviado
    "jobs_enviados": {},       # id → assinatura do último estado enviado
    "conectado": None,         # None = ainda não tentou
    "ultimo_envio": None,
    "ultimo_erro": None,
    "forcar_completo": False,  # a rotina do RPA mudou: manda heartbeat/problemas no próximo tick
    "ip_visto": None,          # IP pelo qual o app/web chamou a API (cabeçalho Host)
}


# ── Identificação: IP da VPS + repositório ────────────────────────────────────

def _ip_valido(texto: str | None) -> str | None:
    try:
        ip = ipaddress.ip_address((texto or "").strip())
    except ValueError:
        return None
    return str(ip) if ip.version == 4 and not ip.is_loopback and not ip.is_unspecified else None


def anotar_host(host: str | None):
    """Middleware da API: guarda o IP do cabeçalho Host (ex.: '192.168.1.100:3068' → '192.168.1.100').
    Dentro do Docker é o jeito de saber o IP da VPS sem APLOGS_IP. Nomes (localhost, DNS) não contam."""
    ip = _ip_valido((host or "").rsplit(":", 1)[0].strip("[]")) if host else None
    if ip and ip != _estado["ip_visto"]:
        _estado["ip_visto"] = ip
        avisar_mudanca()


def _ip_local() -> str | None:
    """IP da interface de saída (fora do Docker = IP da VPS; dentro = IP do container)."""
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
    """Chamado quando a configuração do RPA Proc muda: a aplogs recebe a rotina nova em até TICK_S."""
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

def _sessoes() -> list[tuple[dict, dict]]:
    return [(c, store.ler(c["id"])) for c in certificados.listar()]


def _rpa():
    """Módulo do RPA Proc (import tardio: evita import circular no arranque)."""
    from .rpa_proc import agendador, registro
    return agendador, registro


def _data_curta(iso: str | None) -> str | None:
    """'2026-11-11T15:05:00' (ou com fuso) → '11/11 15:05' na hora local, para o card da aplogs."""
    if not iso:
        return None
    try:
        d = datetime.fromisoformat(iso)
        if d.tzinfo:
            d = d.astimezone().replace(tzinfo=None)
        return d.strftime("%d/%m %H:%M")
    except ValueError:
        return iso


def montar_heartbeat(status_override: str | None = None) -> dict:
    """Os campos simples de 'dados' aparecem no card da aplogs (os 8 primeiros, até 2 níveis):
    por isso a rotina do RPA vem primeiro, com o resumo, e o detalhe vai em rpa_proc.rotina."""
    sessoes = _sessoes()
    ativas = [c["nome"] for c, s in sessoes if s.get("status") == "active"]
    inativas = [c["nome"] for c, s in sessoes if s.get("status") != "active"]
    ident = chave()
    dados = {}
    status, partes = "ok", []
    try:
        agendador, registro = _rpa()
        rotina = agendador.resumo_rotina()
        exec_atual = agendador.rodando()
        ultima = next(iter(registro.execucoes(1)), None)
        dados["rpa_proc"] = {
            "ligado": rotina["ligado"], "modo": rotina["modo"], "janela": rotina["janela"],
            "proxima_execucao": _data_curta(rotina["proxima_execucao"]),
            "ultima_execucao": (f"{ultima.get('status')} {_data_curta(ultima.get('fim') or ultima.get('inicio'))}"
                                if ultima else None),
            "rodando": exec_atual.id if exec_atual else None,
            "rotina": rotina,
            "ultima": ({"id": ultima["id"], "origem": ultima.get("origem"), "modo": ultima.get("modo"),
                        "status": ultima.get("status"), "inicio": ultima.get("inicio"), "fim": ultima.get("fim"),
                        "contagem": ultima.get("contagem")} if ultima else None),
        }
        if rotina["ligado"]:
            partes.append(f"RPA ligado · {rotina['modo'].upper()} · janela {rotina['janela']}"
                          + (f" · próxima {_data_curta(rotina['proxima_execucao'])}" if rotina["proxima_execucao"] else ""))
        else:
            partes.append("RPA desligado")
        if exec_atual:
            partes.append("RPA Proc rodando")
        if ultima and ultima.get("status") == "erro":
            status = "degradado"
            partes.append("última execução do RPA Proc falhou")
        graves = [p for p in agendador.saude() if p["severidade"] in ("erro", "critico")]
        if graves:
            status = "degradado"
            partes += [p["titulo"] for p in graves]
    except Exception:
        logger.debug("[aplogs] sem dados do RPA Proc", exc_info=True)
    # Logo depois da rotina (os campos simples do começo de "dados" são os que aparecem no card):
    # a chave da instância — IP da VPS e repositório (também vão em host/repositorio/branch/commit).
    dados["chave"] = {"ip": ident["ip"], "repositorio": ident["repositorio"], "branch": ident["branch"],
                      "commit": ident["commit"]}
    dados["sessoes"] = {"ativas": len(ativas), "total": len(sessoes), "inativas": inativas,
                        "leitura_incompleta": [c["nome"] for c, s in sessoes
                                               if s.get("status") == "active" and s.get("leitura_completa") is False]}
    dados["fila_cnpj"] = jobs.contagem()
    partes.insert(0, f"{len(ativas)}/{len(sessoes)} sessões ativas")
    if sessoes and not ativas:
        status = "degradado"
        partes.append("nenhuma sessão ativa")
    return {
        "versao": _estado["versao"], "grupo": config.APLOGS_GRUPO,
        "host": ident["ip"] or ident["hostname"], "ambiente": config.APLOGS_AMBIENTE,
        "repositorio": ident["repositorio"], "branch": ident["branch"], "commit": config.GIT_COMMIT,
        "ip": ident["ip"], "chave": ident,
        "intervalo_s": config.APLOGS_INTERVALO_S,
        "iniciado_em": _estado["iniciado_em"],
        "descricao": "API de sessões da Receita (Minhas Autorizações) + RPA Proc (etapa final do "
                     "rpa_proc_eletronica).",
        "status": status_override or status,
        "mensagem": "desligamento normal" if status_override == "parando" else " · ".join(partes),
        "dados": dados,
    }


def montar_problemas() -> dict:
    """Envio de ESTADO: só os problemas que existem agora (a aplogs resolve os que sumirem)."""
    problemas = []
    for c, s in _sessoes():
        st = s.get("status") or "sem_login"
        if st == "active":
            continue
        sem_login = st == "sem_login"
        problemas.append({
            "chave": f"sessao:{c['id']}",
            "titulo": f"{'Sem login' if sem_login else 'Sessão inativa'}: {c['nome']}",
            "descricao": (f"{s.get('motivo') or ''}".strip() +
                          (f" · última verificação {s['last_check_at']}" if s.get("last_check_at") else "") +
                          " — faça o login do certificado no app (aba Sessões).").strip(" ·"),
            "severidade": "aviso",
            "dados": {"certificado_id": c["id"], "status": st},
        })
    try:
        _agendador, registro = _rpa()
        ultima = next(iter(registro.execucoes(1)), None)
        if ultima and ultima.get("status") == "erro":
            problemas.append({"chave": "rpa_proc:execucao", "severidade": "erro",
                              "titulo": "RPA Proc: a última execução falhou",
                              "descricao": f"Execução {ultima['id']}: {ultima.get('motivo') or 'sem motivo'}",
                              "dados": {"execucao": ultima["id"]}})
        erros = ((ultima or {}).get("contagem") or {}).get("erros", 0)
        if ultima and ultima.get("status") != "rodando" and erros:
            problemas.append({"chave": "rpa_proc:erros_itens", "severidade": "aviso",
                              "titulo": f"RPA Proc: {erros} erro(s) na última execução",
                              "descricao": f"Execução {ultima['id']} ({ultima.get('status')}). "
                                           "Veja os logs do módulo rpa_proc e a sub-aba Logs do app.",
                              "dados": {"execucao": ultima["id"], "erros": erros}})
        problemas += _agendador.saude()          # rotina: agendador parado, atrasada, certificados sem sessão
    except Exception:
        logger.debug("[aplogs] sem problemas do RPA Proc", exc_info=True)
    return {"sincronizar": ["sessao:", "rpa_proc:"], "problemas": problemas}


_STATUS_RPA = {"rodando": "rodando", "concluida": "ok", "erro": "erro", "interrompida": "interrompido"}


def _job_rpa(e: dict) -> dict:
    certs = e.get("certificados") or []
    feitos = sum(1 for c in certs if c.get("status") not in ("na fila", "rodando"))
    k = e.get("contagem") or {}
    atual = e.get("atual") or {}
    resumo = (f"{k.get('processados', 0)} processado(s), {k.get('pulados_cache', 0)} pulado(s) pelo cache, "
              f"{k.get('erros', 0)} erro(s)")
    if e.get("modo") == "producao":
        resumo += (f", {k.get('gravados', 0)} gravado(s), {k.get('igual', 0)} igual(is) (nada gravado), "
                   f"{k.get('validados', 0)} validado(s)")
    else:
        resumo += f" · simulação: inseriria {k.get('inseriria', 0)}, atualizaria {k.get('atualizaria', 0)}"
    if e.get("motivo"):
        resumo = f"{e['motivo']} — {resumo}"
    return {
        "id": f"rpa_proc:{e['id']}", "tipo": "rpa_proc",
        "nome": f"RPA Proc · {e.get('origem')} · {str(e.get('modo', '')).upper()}",
        "status": _STATUS_RPA.get(e.get("status"), "rodando"),
        "progresso": round(100 * feitos / len(certs), 1) if certs else None,
        "etapa": " · ".join(str(v) for v in (atual.get("certificado"), atual.get("fase"), atual.get("item")) if v) or None,
        "mensagem": resumo, "iniciado_em": e.get("inicio"), "terminado_em": e.get("fim"),
        "dados": {"contagem": k, "certificados": [{"nome": c.get("nome"), "status": c.get("status")} for c in certs]},
    }


def _job_leitura(j: dict) -> dict:
    r = j.get("resultado") or {}
    return {"id": f"leitura:{j['id']}", "tipo": "leitura_certificado", "nome": j.get("documento"),
            "status": j["status"], "etapa": j.get("etapa"), "mensagem": r.get("mensagem") or j.get("erro"),
            "criado_em": j.get("criado_em"), "iniciado_em": j.get("iniciado_em"),
            "terminado_em": j.get("terminado_em"), "duracao_s": j.get("duracao_s"),
            "dados": {"cliente": j.get("cliente"), "total_recebidas": r.get("total_recebidas")}}


def montar_jobs() -> list[dict]:
    """Só os que mudaram desde o último envio."""
    candidatos = []
    try:
        _agendador, registro = _rpa()
        candidatos += [_job_rpa(e) for e in registro.execucoes(5)]
    except Exception:
        logger.debug("[aplogs] sem execuções do RPA Proc", exc_info=True)
    candidatos += [_job_leitura(j) for j in jobs.listar(limite=300) if j.get("tipo") == "leitura"]
    novos = []
    for j in candidatos:
        assinatura = json.dumps([j["status"], j.get("progresso"), j.get("etapa"), j.get("mensagem")], default=str)
        if _estado["jobs_enviados"].get(j["id"]) != assinatura:
            novos.append((j, assinatura))
    return novos


def montar_filas() -> list[dict]:
    c = jobs.contagem()
    return [{"nome": "busca_cnpj", "pendentes": c["fila"], "rodando": c["rodando"], "concluidos": c["ok"],
             "erros": c["erro"], "workers": config.CONSULTA_WORKERS,
             "dados": {"descricao": "Fila de buscas de CNPJ/CPF e leituras de certificado"}}]


def montar_logs() -> list[dict]:
    lista = logs.consultar(_estado["ultimo_log"], config.APLOGS_NIVEL_LOG, None, None, MAX_LOGS_POR_ENVIO)
    return [{"ts": r["ts"], "nivel": r["nivel"], "modulo": r["modulo"], "mensagem": r["mensagem"],
             "exc": r.get("exc"), "seq": r["seq"],
             "contexto": {k: v for k, v in (("logger", r.get("logger")), ("anexo", r.get("anexo"))) if v}}
            for r in lista]


# ── Ciclos ────────────────────────────────────────────────────────────────────

# Os dados são MONTADOS no event loop (a fila de jobs e as execuções do RPA são mexidas por ele)
# e só o HTTP vai para uma thread.

def _enviar_rapido(lote: list[dict], novos: list[tuple[dict, str]]):
    if lote:
        ultimo = lote[-1]["seq"]
        if _post("logs", {"logs": [{k: v for k, v in item.items() if k != "seq"} for item in lote]}):
            _estado["ultimo_log"] = ultimo
    if novos and _post("jobs", {"jobs": [j for j, _ in novos]}):
        for j, assinatura in novos:
            _estado["jobs_enviados"][j["id"]] = assinatura
        if len(_estado["jobs_enviados"]) > 2000:
            for chave in list(_estado["jobs_enviados"])[:1000]:
                _estado["jobs_enviados"].pop(chave, None)


def _enviar_completo(heartbeat: dict, filas: list[dict], problemas: dict):
    if _post("heartbeat", heartbeat):
        _post("filas", {"filas": filas})
        _post("problemas", problemas)


async def ciclo_rapido():
    """Logs e jobs (a cada TICK_S)."""
    await asyncio.to_thread(_enviar_rapido, montar_logs(), montar_jobs())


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

    lote, novos, heartbeat = montar_logs(), montar_jobs(), montar_heartbeat(status_override="parando")

    def final():
        _enviar_rapido(lote, novos)
        _post("heartbeat", heartbeat)

    try:
        await asyncio.wait_for(asyncio.to_thread(final), 12)
    except Exception:
        pass
