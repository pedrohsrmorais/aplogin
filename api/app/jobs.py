"""
jobs.py
=======
Fila assíncrona de buscas de CNPJ/CPF.

  POST /api/cnpj/jobs  →  um job por CNPJ, na fila
  workers (CONSULTA_WORKERS) processam em paralelo; o app acompanha por GET /api/cnpj/jobs

Desempenho: o caro é LER as páginas dos 9 certificados, não procurar o CNPJ nelas.
  - forçado: o job só aceita leituras iniciadas depois que ele foi criado. Os jobs de uma
    mesma leva compartilham essas leituras (o lock por certificado em session_status faz
    o primeiro ler e os outros reaproveitarem) → 300 CNPJs = 1 leitura de cada certificado.
  - normal: aceita leituras de até CONSULTA_CACHE_S segundos.

Cada busca concluída fica registrada em DATA_DIR/consultas.json (quando foi procurado,
achou ou não) — base do espelho (GET /api/cnpjs) junto com as listas "Recebidas".
Os jobs em si ficam em memória: um restart da API esvazia a fila (o registro fica).
"""

import asyncio
import json
import logging
import os
import time
from uuid import uuid4

from . import certificados, config, consulta, session_status, store
from .certificados import formatar_documento, so_digitos

logger = logging.getLogger("jobs")

MAX_JOBS_GUARDADOS = 3000          # jobs concluídos mais antigos saem da memória

_jobs: dict[str, dict] = {}        # id → job (ordem de criação)
_fila: asyncio.Queue | None = None
_workers: list[asyncio.Task] = []
_registro: dict[str, dict] | None = None
_lock_registro = asyncio.Lock()


# ── Registro das consultas (persistido) ───────────────────────────────────────

def _arquivo_registro():
    return config.DATA_DIR / "consultas.json"


def registro() -> dict[str, dict]:
    global _registro
    if _registro is None:
        try:
            _registro = json.loads(_arquivo_registro().read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            _registro = {}
    return _registro


async def _registrar(job: dict):
    r = job["resultado"]
    async with _lock_registro:
        reg = registro()
        reg[job["digitos"]] = {
            "documento":       job["documento"],
            "encontrado":      r["encontrado"],
            "completo":        r["completo"],
            "forcado":         job["forcar"],
            "consultado_em":   job["terminado_em"],
            "cliente":         job["cliente"],
            "nome":            next((x["empresa"] for x in r["resultados"] if x.get("empresa")), None),
            "certificados":    [x["certificado"]["id"] for x in r["resultados"]],
            "sessoes_inativas": r["sessoes"]["inativas"],
        }
        tmp = _arquivo_registro().with_suffix(".tmp")
        tmp.write_text(json.dumps(reg, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, _arquivo_registro())


# ── Jobs ──────────────────────────────────────────────────────────────────────

def _publico(job: dict) -> dict:
    j = {k: v for k, v in job.items() if not k.startswith("_")}
    if job["status"] == "fila":
        j["posicao"] = posicao(job)
    return j


def posicao(job: dict) -> int:
    na_fila = [j for j in _jobs.values() if j["status"] == "fila"]
    return next((i + 1 for i, j in enumerate(na_fila) if j is job), 0)


def _pendente_igual(digitos: str, forcar: bool) -> dict | None:
    """Job do mesmo documento ainda na fila/rodando que já atende este pedido."""
    for j in reversed(list(_jobs.values())):
        if j.get("digitos") == digitos and j["status"] in ("fila", "rodando") and (j["forcar"] or not forcar):
            return j
    return None


def criar(documentos: list[str], forcar: bool, cliente: str | None) -> dict:
    criados, reaproveitados, invalidos, vistos = [], [], [], set()
    agora_ts = time.time()
    for doc in documentos:
        digitos = so_digitos(doc)
        if len(digitos) not in (11, 14):
            invalidos.append(str(doc))
            continue
        if digitos in vistos:
            continue
        vistos.add(digitos)
        existente = _pendente_igual(digitos, forcar)
        if existente:
            reaproveitados.append(_publico(existente))
            continue
        job = {
            "id":           uuid4().hex[:10],
            "tipo":         "cnpj",
            "documento":    formatar_documento(digitos),
            "digitos":      digitos,
            "forcar":       bool(forcar),
            "cliente":      (cliente or "")[:60] or None,
            "status":       "fila",
            "etapa":        None,
            "criado_em":    store.agora_iso(),
            "iniciado_em":  None,
            "terminado_em": None,
            "duracao_s":    None,
            "resultado":    None,
            "erro":         None,
            "_criado_ts":   agora_ts,
        }
        _jobs[job["id"]] = job
        _fila.put_nowait(job["id"])
        criados.append(job)
    _podar()
    if criados:
        logger.info(f"[jobs] +{len(criados)} na fila ({'forçados' if forcar else 'normais'}) "
                    f"| cliente {cliente or '-'} | {contagem()}")
    return {
        "criados":        [_publico(j) for j in criados],
        "reaproveitados": reaproveitados,
        "invalidos":      invalidos,
    }


def criar_leituras(session_ids: list[int], cliente: str | None) -> dict:
    """Um job por certificado: relê a aba "Recebidas" inteira (todos os CNPJs/CPFs, validade e
    situação) e atualiza o espelho. Certificado com leitura já na fila é reaproveitado."""
    criados, reaproveitados, invalidos = [], [], []
    agora_ts = time.time()
    for sid in dict.fromkeys(session_ids):
        cert = certificados.obter(sid)
        if not cert:
            invalidos.append(str(sid))
            continue
        existente = next((j for j in _jobs.values() if j.get("session_id") == cert["id"]
                          and j["status"] in ("fila", "rodando")), None)
        if existente:
            reaproveitados.append(_publico(existente))
            continue
        job = {
            "id":           uuid4().hex[:10],
            "tipo":         "leitura",
            "session_id":   cert["id"],
            "documento":    f"Certificado {cert['id']} · {cert['nome']}",
            "forcar":       True,
            "cliente":      (cliente or "")[:60] or None,
            "status":       "fila",
            "etapa":        None,
            "criado_em":    store.agora_iso(),
            "iniciado_em":  None,
            "terminado_em": None,
            "duracao_s":    None,
            "resultado":    None,
            "erro":         None,
            "_criado_ts":   agora_ts,
        }
        _jobs[job["id"]] = job
        _fila.put_nowait(job["id"])
        criados.append(job)
    _podar()
    if criados:
        logger.info(f"[jobs] +{len(criados)} leitura(s) de certificado na fila | cliente {cliente or '-'}")
    return {"criados": [_publico(j) for j in criados], "reaproveitados": reaproveitados, "invalidos": invalidos}


async def _executar_leitura(job: dict):
    job["etapa"] = "lendo a aba Recebidas"
    s = await session_status.verificar(job["session_id"], desde_ts=job["_criado_ts"])
    cert = certificados.obter(job["session_id"])
    ativa = s.get("status") == "active"
    if ativa:
        msg = f"{cert['nome']}: {s.get('total_recebidas', 0)} CNPJs/CPFs lidos da aba Recebidas."
    elif s.get("status") == "sem_login":
        msg = f"{cert['nome']}: sem login — faça o login do certificado na aba Sessões."
    else:
        msg = f"{cert['nome']}: sessão inativa ({s.get('motivo')}) — nada foi lido."
    job.update({"status": "ok", "resultado": {
        "ativa": ativa, "status_sessao": s.get("status"), "total_recebidas": s.get("total_recebidas", 0) if ativa else 0,
        "motivo": s.get("motivo"), "lido_em": s.get("last_check_at"), "mensagem": msg,
    }})


def _podar():
    concluidos = [j for j in _jobs.values() if j["status"] in ("ok", "erro")]
    for j in concluidos[:max(0, len(_jobs) - MAX_JOBS_GUARDADOS)]:
        _jobs.pop(j["id"], None)


def limpar_concluidos() -> int:
    ids = [i for i, j in _jobs.items() if j["status"] in ("ok", "erro")]
    for i in ids:
        _jobs.pop(i)
    return len(ids)


def contagem() -> dict:
    c = {"fila": 0, "rodando": 0, "ok": 0, "erro": 0}
    for j in _jobs.values():
        c[j["status"]] += 1
    return c


def listar(ids: list[str] | None = None, limite: int = 300) -> list[dict]:
    if ids:
        return [_publico(_jobs[i]) for i in ids if i in _jobs]
    todos = list(_jobs.values())
    rodando = [j for j in todos if j["status"] == "rodando"]
    fila = [j for j in todos if j["status"] == "fila"]
    feitos = sorted((j for j in todos if j["status"] in ("ok", "erro")),
                    key=lambda j: j["terminado_em"] or "", reverse=True)
    return [_publico(j) for j in (rodando + fila + feitos)[:limite]]


def obter(job_id: str) -> dict | None:
    j = _jobs.get(job_id)
    return _publico(j) if j else None


# ── Workers ───────────────────────────────────────────────────────────────────

async def _executar(job: dict):
    job.update({"status": "rodando", "iniciado_em": store.agora_iso(), "etapa": "lendo certificados"})
    inicio = time.monotonic()
    total = len(certificados.listar())
    lidos = 0

    def progresso(_id, _sessao):
        nonlocal lidos
        lidos += 1
        job["etapa"] = f"{lidos}/{total} certificados"

    try:
        if job.get("tipo") == "leitura":
            await _executar_leitura(job)
            job.update({"terminado_em": store.agora_iso(), "duracao_s": round(time.monotonic() - inicio, 1),
                        "etapa": None})
            return
        r = await consulta.consultar(job["digitos"], forcar=job["forcar"], desde_ts=job["_criado_ts"],
                                     ao_concluir=progresso)
        job.update({"status": "ok", "resultado": {
            "encontrado": r["encontrado"], "completo": r["completo"], "mensagem": r["mensagem"],
            "resultados": r["resultados"],
            # resumo (a fila é consultada a cada 2s pelo app: nada de listas grandes aqui)
            "sessoes": {"ativas": len(r["sessoes"]["ativas"]),
                        "inativas": [s["nome"] for s in r["sessoes"]["inativas"]]},
        }})
    except Exception as e:
        logger.exception(f"[jobs] falha no job {job['id']} ({job['documento']})")
        job.update({"status": "erro", "erro": str(e)})
    job.update({"terminado_em": store.agora_iso(), "duracao_s": round(time.monotonic() - inicio, 1), "etapa": None})
    if job["status"] == "ok":
        try:
            await _registrar(job)
        except Exception:
            logger.exception("[jobs] falha ao gravar o registro de consultas")


async def _worker(n: int):
    while True:
        job_id = await _fila.get()
        try:
            job = _jobs.get(job_id)
            if job and job["status"] == "fila":
                await _executar(job)
        finally:
            _fila.task_done()


def iniciar():
    global _fila
    _fila = asyncio.Queue()
    registro()
    _workers.extend(asyncio.create_task(_worker(i)) for i in range(max(1, config.CONSULTA_WORKERS)))
    logger.info(f"[jobs] {len(_workers)} workers de busca prontos")


async def encerrar():
    """Cancela os workers e ESPERA eles pararem (antes de a API fechar o navegador)."""
    for t in _workers:
        t.cancel()
    await asyncio.gather(*_workers, return_exceptions=True)
    _workers.clear()
