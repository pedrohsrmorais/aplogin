"""
registro.py
===========
Tudo que o RPA Proc faz fica registrado em DATA_DIR/rpa_proc/:

  eventos.jsonl            linha do tempo (o que rolou / está rolando) — também em memória
  execucoes.json           uma entrada por execução (início, fim, contadores, status)
  resultados/<exec>.jsonl  cada procuração processada: dados extraídos, a linha do banco como
                           estava (antes), a linha nova, ação no banco (gravada / simulada:
                           inseriria · atualizaria · igual)
  aplicados/<exec>.json    itens de uma SIMULAÇÃO gravados depois no banco pelo botão "Gravar
                           selecionados" (quando, quem, em qual diário de desfazer)
  desfazer/                diário de desfazer de toda gravação no banco (diario.py)
  processados_<modo>.json  cache por (cnpj, certificado_sessao, validade), como o
                           cnpj_ja_processado do RPA. Um por modo: a simulação nunca faz a
                           produção pular itens.
"""

import json
import logging
import os
import threading
from collections import deque
from datetime import datetime, timezone

from .. import config

logger = logging.getLogger("rpa_proc")
_NIVEL_LOG = {"aviso": logging.WARNING, "erro": logging.ERROR}

MAX_EVENTOS_MEMORIA = 20000
MAX_EXECUCOES = 300

_lock = threading.Lock()
_eventos: deque = deque(maxlen=MAX_EVENTOS_MEMORIA)
_seq = 0
_execucoes: dict[str, dict] = {}
_cache: dict[str, dict] = {}


def pasta():
    p = config.DATA_DIR / "rpa_proc"
    (p / "resultados").mkdir(parents=True, exist_ok=True)
    return p


def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _gravar_json(caminho, dados):
    tmp = caminho.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, caminho)


_carregado = False


def carregar():
    """Lê o que já existe no disco (restart da API não perde histórico). Só uma vez."""
    global _seq, _carregado
    if _carregado:
        return
    _carregado = True
    p = pasta()
    try:
        for e in json.loads((p / "execucoes.json").read_text(encoding="utf-8")):
            if e.get("status") == "rodando":
                e["status"] = "interrompida"
                e["motivo"] = "a API reiniciou durante a execução"
            _execucoes[e["id"]] = e
    except (FileNotFoundError, ValueError):
        pass
    try:
        with open(p / "eventos.jsonl", encoding="utf-8") as f:
            for linha in deque(f, maxlen=MAX_EVENTOS_MEMORIA):
                try:
                    ev = json.loads(linha)
                    _eventos.append(ev)
                    _seq = max(_seq, ev.get("seq", 0))
                except ValueError:
                    pass
    except FileNotFoundError:
        pass


# ── Eventos ───────────────────────────────────────────────────────────────────

def evento(mensagem: str, nivel: str = "info", tipo: str = "geral", execucao: str | None = None,
           certificado: str | None = None, fase: str | None = None, documento: str | None = None,
           validade: str | None = None, dados: dict | None = None) -> dict:
    """nivel: info | acao (mexeu no banco/portal) | simulacao | aviso | erro."""
    global _seq
    with _lock:
        _seq += 1
        ev = {"seq": _seq, "ts": agora_iso(), "nivel": nivel, "tipo": tipo, "execucao": execucao,
              "certificado": certificado, "fase": fase, "documento": documento, "validade": validade,
              "mensagem": mensagem, **({"dados": dados} if dados else {})}
        _eventos.append(ev)
        try:
            with open(pasta() / "eventos.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
        except OSError:
            pass
    if execucao is None:
        # Eventos fora de uma execução (configuração, cache) também vão para o log técnico e, por ele,
        # para a aplogs. Os de execução já são logados pelo executor.
        logger.log(_NIVEL_LOG.get(nivel, logging.INFO), mensagem)
    return ev


def eventos(desde_seq: int = 0, execucao: str | None = None, nivel: str | None = None,
            limite: int = 500) -> list[dict]:
    lista = [e for e in list(_eventos) if e["seq"] > desde_seq
             and (not execucao or e.get("execucao") == execucao)
             and (not nivel or e["nivel"] == nivel)]
    return lista[-limite:]


def ultimo_seq() -> int:
    return _seq


# ── Execuções ────────────────────────────────────────────────────────────────

def nova_execucao(dados: dict) -> dict:
    with _lock:
        _execucoes[dados["id"]] = dados
        _podar()
        _gravar_json(pasta() / "execucoes.json", list(_execucoes.values()))
    return dados


def salvar_execucao(execucao: dict):
    with _lock:
        _execucoes[execucao["id"]] = execucao
        _gravar_json(pasta() / "execucoes.json", list(_execucoes.values()))


def _podar():
    for chave in list(_execucoes)[:max(0, len(_execucoes) - MAX_EXECUCOES)]:
        _execucoes.pop(chave, None)


def execucoes(limite: int = 100) -> list[dict]:
    return list(reversed(list(_execucoes.values())))[:limite]


def execucao(exec_id: str) -> dict | None:
    return _execucoes.get(exec_id)


# ── Resultados (uma linha por procuração processada) ─────────────────────────

def resultado(exec_id: str, dados: dict):
    with _lock:
        with open(pasta() / "resultados" / f"{exec_id}.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(dados, ensure_ascii=False) + "\n")


def resultados(exec_id: str) -> list[dict]:
    try:
        with open(pasta() / "resultados" / f"{exec_id}.jsonl", encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]
    except FileNotFoundError:
        return []


def _arquivo_aplicados(exec_id: str):
    p = pasta() / "aplicados"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{exec_id}.json"


def aplicados(exec_id: str) -> dict:
    """{índice do resultado (texto): {diario, ts, por, ok, erro}} dos itens já gravados."""
    try:
        return json.loads(_arquivo_aplicados(exec_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def marcar_aplicado(exec_id: str, indice: int, info: dict):
    with _lock:
        dados = aplicados(exec_id)
        dados[str(indice)] = info
        _gravar_json(_arquivo_aplicados(exec_id), dados)


# ── Cache de itens processados ───────────────────────────────────────────────

def _arquivo_cache(modo: str):
    return pasta() / f"processados_{modo}.json"


def cache(modo: str) -> dict:
    if modo not in _cache:
        try:
            _cache[modo] = json.loads(_arquivo_cache(modo).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            _cache[modo] = {}
    return _cache[modo]


def chave(cnpj: str, sessao: str, validade: str) -> str:
    return f"{cnpj}|{sessao}|{validade}"


def marcar_processado(modo: str, cnpj: str, sessao: str, validade: str, status: str, situacao_servicos: str,
                      dados: dict | None = None):
    """dados: o que foi lido da procuração (nome, serviços, data...). As Ativas precisam disso para
    montar a linha consolidada do CNPJ sem abrir de novo o PDF de cada uma."""
    with _lock:
        c = cache(modo)
        c[chave(cnpj, sessao, validade)] = {"status": status, "situacao_servicos": situacao_servicos,
                                            "processado_em": agora_iso(), **({"dados": dados} if dados else {})}
        _gravar_json(_arquivo_cache(modo), c)


def limpar_cache(modo: str) -> int:
    with _lock:
        n = len(cache(modo))
        _cache[modo] = {}
        _gravar_json(_arquivo_cache(modo), {})
        return n
