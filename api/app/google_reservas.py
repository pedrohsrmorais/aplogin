"""
google_reservas.py
==================
Fila das SESSÕES GOOGLE: as automações "grudam" numa sessão Google livre, usam e devolvem.
É o mesmo contrato das reservas de certificado (reservas.py), com uma diferença: não tem certificado,
então há UMA fila só (qualquer sessão Google livre serve).

    POST /api/google/reservas                    reserva uma sessão Google ATIVA e livre → token + cookies/storage
                                                 Sem sessão livre: espera na fila até "esperar_s" ou 409 na hora.
    POST /api/google/reservas/{token}/renovar    estende o prazo
    POST /api/google/reservas/{token}/concluir   devolve ("invalida": true = não funcionou → inativa)

Reserva vencida (expira_em) é liberada e a sessão é verificada antes de ser entregue de novo.
As reservas ficam no arquivo da sessão (sobrevivem a um restart). A fila de espera fica em memória.

Usa os mesmos limites das reservas de certificado (RESERVA_DURACAO_S, RESERVA_MAX_S, RESERVA_ESPERA_MAX_S).
Não importa nada de reservas.py: mudar aqui não mexe nas sessões de certificado.
"""

import asyncio
import hmac
import itertools
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

from . import config, cookies, google_status, google_store

logger = logging.getLogger("sessoes_google")

TICK_S = 2

_espera: deque = deque()                 # pedidos esperando uma sessão Google livre (ordem de chegada)
_seq = itertools.count(1)
_tarefa: asyncio.Task | None = None


class Indisponivel(Exception):
    """Não há sessão Google livre (ou a sessão pedida não está livre)."""


class NaoEncontrada(Exception):
    """Token de reserva desconhecido (já concluída, vencida ou inválida)."""


@dataclass
class Pedido:
    cliente: str
    duracao_s: int
    futuro: asyncio.Future
    id: int = field(default_factory=lambda: next(_seq))
    desde: str = field(default_factory=google_store.agora_iso)


def duracao_valida(duracao_s: int | None) -> int:
    return max(30, min(int(duracao_s or config.RESERVA_DURACAO_S), config.RESERVA_MAX_S))


# ── Sessões livres ────────────────────────────────────────────────────────────

def livre(n: int, sessao: dict | None = None) -> bool:
    s = sessao if sessao is not None else google_store.ler(n)
    return bool(s and s.get("status") == "active" and google_status.tem_cookies(s)
                and not google_status.em_verificacao(n))


def _livres() -> list[tuple[int, dict]]:
    """Sessões Google livres, a menos usada recentemente primeiro (reveza as sessões)."""
    lista = [(s["sessao"], s) for s in google_store.listar() if livre(s["sessao"], s)]
    return sorted(lista, key=lambda item: (item[1].get("ultimo_uso") or "", item[0]))


def _ocupar(n: int, sessao: dict, cliente: str, duracao_s: int) -> dict:
    """Marca a sessão como ocupada. Sem await no meio: ninguém pega a mesma sessão."""
    agora = time.time()
    sessao.update({
        "status":     "busy",
        "reserva":    {"token": secrets.token_urlsafe(24), "cliente": cliente, "inicio": google_store.iso_de(agora),
                       "expira_em": google_store.iso_de(agora + duracao_s), "duracao_s": duracao_s,
                       "renovada_em": None},
        "usos":       int(sessao.get("usos") or 0) + 1,
        "ultimo_uso": google_store.iso_de(agora),
    })
    google_store.gravar(n, sessao)
    logger.info(f"[{google_status.nome(n)}] reservada por '{cliente}' até {sessao['reserva']['expira_em']}")
    return sessao


def entregar():
    """Entrega sessões que ficaram livres a quem está esperando (ordem de chegada)."""
    while _espera:
        pedido = _espera[0]
        if pedido.futuro.done():              # desistiu (timeout / conexão fechada)
            _espera.popleft()
            continue
        livres = _livres()
        if not livres:
            break
        _espera.popleft()
        n, s = livres[0]
        _ocupar(n, s, pedido.cliente, pedido.duracao_s)
        pedido.futuro.set_result(n)


# ── Operações ─────────────────────────────────────────────────────────────────

async def reservar(cliente: str, duracao_s: int | None = None, esperar_s: int = 0,
                   sessao_n: int | None = None) -> tuple[dict, float]:
    """Reserva uma sessão Google livre. Retorna (sessão já ocupada, segundos esperados)."""
    duracao_s = duracao_valida(duracao_s)
    esperar_s = max(0, min(int(esperar_s or 0), config.RESERVA_ESPERA_MAX_S))
    cliente = " ".join((cliente or "").split())[:120] or "sem nome"

    if sessao_n is not None:                       # uma sessão específica (sem fila)
        s = google_store.ler(sessao_n)
        if not livre(sessao_n, s):
            raise Indisponivel(f"A sessão Google {sessao_n} não está livre ({_descrever(sessao_n, s)})")
        return _ocupar(sessao_n, s, cliente, duracao_s), 0.0

    entregar()                                     # quem já esperava tem prioridade
    if not _espera:
        livres = _livres()
        if livres:
            n, s = livres[0]
            return _ocupar(n, s, cliente, duracao_s), 0.0
    if esperar_s <= 0:
        raise Indisponivel(f"Nenhuma sessão Google livre agora ({_resumo()})")

    inicio = time.monotonic()
    pedido = Pedido(cliente, duracao_s, asyncio.get_running_loop().create_future())
    _espera.append(pedido)
    logger.info(f"[Google] '{cliente}' esperando uma sessão livre (até {esperar_s}s, posição {len(_espera)})")
    try:
        await asyncio.wait({pedido.futuro}, timeout=esperar_s)
    except asyncio.CancelledError:
        if pedido.futuro.done() and not pedido.futuro.cancelled():
            _devolver(pedido.futuro.result(), "cancelada", None, "o cliente desistiu da espera")
        else:
            pedido.futuro.cancel()
        _tirar_da_fila(pedido)
        raise
    if pedido.futuro.done() and not pedido.futuro.cancelled():
        n = pedido.futuro.result()
        return google_store.ler(n), time.monotonic() - inicio
    pedido.futuro.cancel()
    _tirar_da_fila(pedido)
    raise Indisponivel(f"Nenhuma sessão Google ficou livre em {esperar_s}s ({_resumo()})")


def _tirar_da_fila(pedido: Pedido):
    if pedido in _espera:
        _espera.remove(pedido)


def achar(token: str) -> tuple[int, dict]:
    """(sessão, dados) da reserva com este token."""
    token = token or ""
    for s in google_store.listar():
        r = s.get("reserva") or {}
        if s.get("status") == "busy" and r.get("token") and hmac.compare_digest(r["token"], token):
            return s["sessao"], s
    raise NaoEncontrada("Reserva Google não encontrada: já foi concluída, venceu ou o token está errado")


def renovar(token: str, duracao_s: int | None = None) -> tuple[int, dict]:
    n, s = achar(token)
    duracao_s = duracao_valida(duracao_s or (s["reserva"].get("duracao_s")))
    agora = time.time()
    s["reserva"].update({"expira_em": google_store.iso_de(agora + duracao_s),
                         "renovada_em": google_store.iso_de(agora), "duracao_s": duracao_s})
    google_store.gravar(n, s)
    logger.info(f"[{google_status.nome(n)}] reserva de '{s['reserva']['cliente']}' renovada até {s['reserva']['expira_em']}")
    return n, s


def concluir(token: str, invalida: bool = False, motivo: str | None = None,
             dados_novos: dict | None = None) -> tuple[int, dict]:
    n, _s = achar(token)
    return n, _devolver(n, "invalida" if invalida else "concluida", dados_novos, motivo)


def liberar(n: int, por: str) -> dict:
    """Libera à força uma sessão ocupada (pela web/app). A sessão é verificada antes de voltar."""
    s = google_store.ler(n)
    if not s or s.get("status") != "busy":
        raise Indisponivel(f"A sessão Google {n} não está ocupada")
    return _devolver(n, "liberada", None, f"liberada à força por {por}", verificar=True)


def _devolver(n: int, resultado: str, dados_novos: dict | None, motivo: str | None,
              verificar: bool = False) -> dict:
    s = google_store.ler(n) or {}
    reserva = s.pop("reserva", None) or {}
    cliente = reserva.get("cliente") or "?"
    s["ultima_reserva"] = {"cliente": cliente, "inicio": reserva.get("inicio"), "fim": google_store.agora_iso(),
                           "resultado": resultado, "motivo": motivo}
    if dados_novos:
        lista = cookies.normalizar(dados_novos.get("cookies") or [])
        if lista:
            s["cookies"] = lista
        for campo in ("local_storage", "session_storage"):
            if dados_novos.get(campo) is not None:
                s[campo] = {k: str(v) for k, v in dados_novos[campo].items()}
    if resultado == "invalida":
        s.update({"status": "inactive",
                  "motivo": f"devolvida como inválida por '{cliente}'" + (f": {motivo}" if motivo else "")})
    else:
        s.update({"status": "active", "motivo": None})
    if verificar:
        google_status.agendar(n, ao_concluir=lambda _n, _r: entregar())
    google_store.gravar(n, s)
    logger.info(f"[{google_status.nome(n)}] reserva de '{cliente}' {resultado}" + (f" ({motivo})" if motivo else "")
                + f" → {s['status']}")
    if not verificar:
        entregar()
    return s


def vencer_expiradas():
    for s in google_store.listar():
        r = s.get("reserva") or {}
        if s.get("status") != "busy":
            continue
        idade = google_store.idade_s(r.get("expira_em"))
        if idade is None or idade >= 0:
            _devolver(s["sessao"], "venceu", None, f"a reserva venceu em {r.get('expira_em')} sem ser concluída",
                      verificar=True)


# ── Visão geral ───────────────────────────────────────────────────────────────

def _descrever(n: int, s: dict | None) -> str:
    if not s:
        return "não existe"
    if google_status.em_verificacao(n):
        return "sendo verificada"
    st = s.get("status")
    if st == "busy":
        return f"ocupada por '{(s.get('reserva') or {}).get('cliente')}'"
    return {"active": "ativa", "inactive": "inativa"}.get(st, st or "?")


def _resumo() -> str:
    c = contagem()
    return (f"{c['livres']} livre(s), {c['ocupadas']} ocupada(s), {c['inativas']} inativa(s), "
            f"{c['esperando']} esperando")


def contagem() -> dict:
    c = {"total": 0, "livres": 0, "ocupadas": 0, "verificando": 0, "inativas": 0,
         "limite": config.GOOGLE_MAX_SESSOES}
    for s in google_store.listar():
        n, st = s["sessao"], s.get("status")
        c["total"] += 1
        if st == "busy":
            c["ocupadas"] += 1
        elif st == "active" and google_status.em_verificacao(n):
            c["verificando"] += 1
        elif st == "active" and google_status.tem_cookies(s):
            c["livres"] += 1
        else:
            c["inativas"] += 1
    c["esperando"] = len([p for p in _espera if not p.futuro.done()])
    return c


def fila_de_espera() -> list[dict]:
    return [{"id": p.id, "cliente": p.cliente, "desde": p.desde, "posicao": i + 1}
            for i, p in enumerate(p for p in _espera if not p.futuro.done())]


def publica(reserva: dict | None) -> dict | None:
    if not reserva:
        return None
    return {k: v for k, v in reserva.items() if k != "token"}


def reservas_em_andamento() -> list[dict]:
    return [{"sessao": s["sessao"], **(publica(s.get("reserva")) or {})}
            for s in google_store.listar() if s.get("status") == "busy"]


# ── Ciclo ─────────────────────────────────────────────────────────────────────

async def _loop():
    while True:
        try:
            vencer_expiradas()
            entregar()
        except Exception:
            logger.exception("[sessões Google] falha no ciclo das reservas")
        await asyncio.sleep(TICK_S)


def iniciar():
    global _tarefa
    _tarefa = asyncio.create_task(_loop())


async def encerrar():
    global _tarefa
    if _tarefa:
        _tarefa.cancel()
        _tarefa = None
    for p in _espera:
        if not p.futuro.done():
            p.futuro.cancel()
    _espera.clear()
