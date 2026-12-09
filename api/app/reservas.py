"""
reservas.py
===========
Fila de sessões: as automações "grudam" numa sessão livre de um certificado, usam à vontade e
depois concluem (devolvem).

    POST /api/reservas                    reserva uma sessão ATIVA e livre do certificado pedido.
                                          A sessão passa a "busy" (ocupada) e a resposta traz o
                                          token da reserva + cookies/storage para usar.
                                          Sem sessão livre: espera na fila até "esperar_s" (FIFO por
                                          certificado) ou volta 409 na hora.
    POST /api/reservas/{token}/renovar    estende o prazo (atividade longa).
    POST /api/reservas/{token}/concluir   devolve: a sessão volta para "active" (ou "inactive" se a
                                          automação disser que ela não funcionou). Pode mandar os
                                          cookies/storage atualizados.

Uma reserva que não é concluída nem renovada vence (expira_em): a sessão é liberada e verificada
antes de ser entregue de novo (enquanto verifica, não é entregue a ninguém).

As reservas ficam no arquivo da sessão (sobrevivem a um restart da API). A fila de espera fica em
memória: são pedidos HTTP abertos esperando uma sessão.
"""

import asyncio
import hmac
import itertools
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field

from . import certificados, config, cookies, session_status, store

logger = logging.getLogger("reservas")

TICK_S = 2

_espera: dict[int, deque] = {}           # id do certificado → pedidos esperando uma sessão
_seq = itertools.count(1)
_tarefa: asyncio.Task | None = None


class Indisponivel(Exception):
    """Não há sessão livre (ou a sessão pedida não está livre)."""


class NaoEncontrada(Exception):
    """Token de reserva desconhecido (já concluída, vencida ou inválida)."""


@dataclass
class Pedido:
    cliente: str
    duracao_s: int
    futuro: asyncio.Future
    id: int = field(default_factory=lambda: next(_seq))
    desde: str = field(default_factory=store.agora_iso)


def duracao_valida(duracao_s: int | None) -> int:
    return max(30, min(int(duracao_s or config.RESERVA_DURACAO_S), config.RESERVA_MAX_S))


def _nome(cert_id: int, n: int) -> str:
    return session_status.nome(cert_id, n)


# ── Sessões livres ────────────────────────────────────────────────────────────

def livre(cert_id: int, n: int, sessao: dict | None = None) -> bool:
    s = sessao if sessao is not None else store.ler(cert_id, n)
    return (s.get("status") == "active" and session_status.tem_login(s)
            and not session_status.em_verificacao(cert_id, n))


def _livres(cert: dict) -> list[tuple[int, dict]]:
    """Sessões livres do certificado, a menos usada recentemente primeiro (reveza as sessões)."""
    lista = []
    for n in certificados.numeros_sessoes(cert):
        s = store.ler(cert["id"], n)
        if livre(cert["id"], n, s):
            lista.append((n, s))
    return sorted(lista, key=lambda item: (item[1].get("ultimo_uso") or "", item[0]))


def _ocupar(cert_id: int, n: int, sessao: dict, cliente: str, duracao_s: int) -> dict:
    """Marca a sessão como ocupada. Sem await no meio: ninguém pega a mesma sessão."""
    agora = time.time()
    sessao.update({
        "status":     "busy",
        "reserva":    {"token": secrets.token_urlsafe(24), "cliente": cliente, "inicio": store.iso_de(agora),
                       "expira_em": store.iso_de(agora + duracao_s), "duracao_s": duracao_s,
                       "renovada_em": None},
        "usos":       int(sessao.get("usos") or 0) + 1,
        "ultimo_uso": store.iso_de(agora),
    })
    store.gravar(cert_id, n, sessao)
    logger.info(f"[{_nome(cert_id, n)}] reservada por '{cliente}' até {sessao['reserva']['expira_em']}")
    return sessao


def entregar(cert_id: int | None = None):
    """Entrega sessões que ficaram livres a quem está esperando na fila (ordem de chegada)."""
    ids = [cert_id] if cert_id is not None else list(_espera)
    for cid in ids:
        fila = _espera.get(cid)
        cert = certificados.obter(cid)
        while fila and cert:
            pedido = fila[0]
            if pedido.futuro.done():          # desistiu (timeout / conexão fechada)
                fila.popleft()
                continue
            livres = _livres(cert)
            if not livres:
                break
            fila.popleft()
            n, s = livres[0]
            _ocupar(cid, n, s, pedido.cliente, pedido.duracao_s)
            pedido.futuro.set_result(n)
        if fila is not None and not fila:
            _espera.pop(cid, None)


# ── Operações ─────────────────────────────────────────────────────────────────

async def reservar(cert: dict, cliente: str, duracao_s: int | None = None, esperar_s: int = 0,
                   sessao_n: int | None = None) -> tuple[dict, float]:
    """Reserva uma sessão livre do certificado. Retorna (sessão já ocupada, segundos esperados)."""
    cid = cert["id"]
    duracao_s = duracao_valida(duracao_s)
    esperar_s = max(0, min(int(esperar_s or 0), config.RESERVA_ESPERA_MAX_S))
    cliente = " ".join((cliente or "").split())[:120] or "sem nome"

    if sessao_n is not None:                       # uma sessão específica (ex.: "Usar sessão" do app)
        s = store.ler(cid, sessao_n)
        if not livre(cid, sessao_n, s):
            raise Indisponivel(f"A sessão {sessao_n} de {cert['nome']} não está livre ({_descrever(cid, sessao_n, s)})")
        return _ocupar(cid, sessao_n, s, cliente, duracao_s), 0.0

    entregar(cid)                                  # quem já esperava tem prioridade
    if not _espera.get(cid):
        livres = _livres(cert)
        if livres:
            n, s = livres[0]
            return _ocupar(cid, n, s, cliente, duracao_s), 0.0
    if esperar_s <= 0:
        raise Indisponivel(f"Nenhuma sessão livre de {cert['nome']} agora ({_resumo_cert(cert)})")

    inicio = time.monotonic()
    pedido = Pedido(cliente, duracao_s, asyncio.get_running_loop().create_future())
    _espera.setdefault(cid, deque()).append(pedido)
    logger.info(f"[{cert['nome']}] '{cliente}' esperando uma sessão livre (até {esperar_s}s, "
                f"posição {len(_espera[cid])})")
    try:
        await asyncio.wait({pedido.futuro}, timeout=esperar_s)
    except asyncio.CancelledError:
        # A conexão caiu enquanto esperava. Se a sessão já tinha sido entregue, devolve.
        if pedido.futuro.done() and not pedido.futuro.cancelled():
            _devolver(cid, pedido.futuro.result(), "cancelada", None, "o cliente desistiu da espera")
        else:
            pedido.futuro.cancel()
        _tirar_da_fila(cid, pedido)
        raise
    if pedido.futuro.done() and not pedido.futuro.cancelled():
        n = pedido.futuro.result()
        return store.ler(cid, n), time.monotonic() - inicio
    pedido.futuro.cancel()
    _tirar_da_fila(cid, pedido)
    raise Indisponivel(f"Nenhuma sessão de {cert['nome']} ficou livre em {esperar_s}s ({_resumo_cert(cert)})")


def _tirar_da_fila(cid: int, pedido: Pedido):
    fila = _espera.get(cid)
    if fila and pedido in fila:
        fila.remove(pedido)
    if fila is not None and not fila:
        _espera.pop(cid, None)


def achar(token: str) -> tuple[int, int, dict]:
    """(certificado, sessão, dados) da reserva com este token."""
    token = token or ""
    for cert, n in certificados.todas_sessoes():
        s = store.ler(cert["id"], n)
        r = s.get("reserva") or {}
        if s.get("status") == "busy" and r.get("token") and hmac.compare_digest(r["token"], token):
            return cert["id"], n, s
    raise NaoEncontrada("Reserva não encontrada: já foi concluída, venceu ou o token está errado")


def renovar(token: str, duracao_s: int | None = None) -> tuple[int, int, dict]:
    cid, n, s = achar(token)
    duracao_s = duracao_valida(duracao_s or (s["reserva"].get("duracao_s")))
    agora = time.time()
    s["reserva"].update({"expira_em": store.iso_de(agora + duracao_s), "renovada_em": store.iso_de(agora),
                         "duracao_s": duracao_s})
    store.gravar(cid, n, s)
    logger.info(f"[{_nome(cid, n)}] reserva de '{s['reserva']['cliente']}' renovada até {s['reserva']['expira_em']}")
    return cid, n, s


def concluir(token: str, invalida: bool = False, motivo: str | None = None, dados_novos: dict | None = None
             ) -> tuple[int, int, dict]:
    """A automação terminou. invalida=True: a sessão não funcionou (vai para inativa)."""
    cid, n, _s = achar(token)
    s = _devolver(cid, n, "invalida" if invalida else "concluida", dados_novos, motivo)
    return cid, n, s


def liberar(cert_id: int, n: int, por: str) -> dict:
    """Libera à força uma sessão ocupada (pela web/app). A sessão é verificada antes de voltar."""
    s = store.ler(cert_id, n)
    if s.get("status") != "busy":
        raise Indisponivel(f"A sessão {n} não está ocupada")
    s = _devolver(cert_id, n, "liberada", None, f"liberada à força por {por}", verificar=True)
    return s


def _devolver(cid: int, n: int, resultado: str, dados_novos: dict | None, motivo: str | None,
              verificar: bool = False) -> dict:
    s = store.ler(cid, n)
    reserva = s.pop("reserva", None) or {}
    cliente = reserva.get("cliente") or "?"
    s["ultima_reserva"] = {"cliente": cliente, "inicio": reserva.get("inicio"), "fim": store.agora_iso(),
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
        # Já conta como "em verificação" antes de gravar: não é entregue até a verificação terminar
        session_status.agendar(cid, n, ao_concluir=lambda c, _n, _r: entregar(c))
    store.gravar(cid, n, s)
    logger.info(f"[{_nome(cid, n)}] reserva de '{cliente}' {resultado}" + (f" ({motivo})" if motivo else "")
                + f" → {s['status']}")
    if not verificar:
        entregar(cid)
    return s


def vencer_expiradas():
    """Reservas que passaram do prazo: a sessão volta e é verificada antes de ser entregue de novo."""
    for cert, n in certificados.todas_sessoes():
        s = store.ler(cert["id"], n)
        r = s.get("reserva") or {}
        if s.get("status") != "busy":
            continue
        idade = store.idade_s(r.get("expira_em"))
        if idade is None or idade >= 0:            # sem prazo legível ou já passou
            _devolver(cert["id"], n, "venceu", None,
                      f"a reserva venceu em {r.get('expira_em')} sem ser concluída", verificar=True)


# ── Visão geral ───────────────────────────────────────────────────────────────

def _descrever(cid: int, n: int, s: dict) -> str:
    if session_status.em_verificacao(cid, n):
        return "sendo verificada"
    st = s.get("status") or "sem_login"
    if st == "busy":
        return f"ocupada por '{(s.get('reserva') or {}).get('cliente')}'"
    return {"active": "ativa", "inactive": "inativa", "sem_login": "sem login"}.get(st, st)


def _resumo_cert(cert: dict) -> str:
    c = contagem(cert)
    return (f"{c['livres']} livre(s), {c['ocupadas']} ocupada(s), {c['inativas']} inativa(s), "
            f"{c['sem_login']} sem login, {c['esperando']} esperando")


def contagem(cert: dict) -> dict:
    c = {"total": 0, "livres": 0, "ocupadas": 0, "verificando": 0, "inativas": 0, "sem_login": 0}
    for n in certificados.numeros_sessoes(cert):
        s = store.ler(cert["id"], n)
        st = s.get("status") or "sem_login"
        c["total"] += 1
        if st == "busy":
            c["ocupadas"] += 1
        elif st == "active" and session_status.em_verificacao(cert["id"], n):
            c["verificando"] += 1
        elif st == "active" and session_status.tem_login(s):
            c["livres"] += 1
        elif st == "sem_login" or not session_status.tem_login(s):
            c["sem_login"] += 1
        else:
            c["inativas"] += 1
    c["esperando"] = len([p for p in _espera.get(cert["id"]) or [] if not p.futuro.done()])
    return c


def fila_de_espera(cert_id: int) -> list[dict]:
    return [{"id": p.id, "cliente": p.cliente, "desde": p.desde, "posicao": i + 1}
            for i, p in enumerate(p for p in _espera.get(cert_id) or [] if not p.futuro.done())]


def publica(reserva: dict | None) -> dict | None:
    """A reserva sem o token (para listar na web/app)."""
    if not reserva:
        return None
    return {k: v for k, v in reserva.items() if k != "token"}


def visao_geral() -> list[dict]:
    """Por certificado: contagem, reservas em andamento e quem está esperando."""
    saida = []
    for cert in certificados.listar():
        reservas = []
        for n in certificados.numeros_sessoes(cert):
            s = store.ler(cert["id"], n)
            if s.get("status") == "busy":
                reservas.append({"sessao": n, **(publica(s.get("reserva")) or {})})
        saida.append({"certificado": certificados.identificacao(cert), "contagem": contagem(cert),
                      "reservas": reservas, "esperando": fila_de_espera(cert["id"])})
    return saida


# ── Ciclo ─────────────────────────────────────────────────────────────────────

async def _loop():
    while True:
        try:
            vencer_expiradas()
            entregar()
        except Exception:
            logger.exception("[reservas] falha no ciclo")
        await asyncio.sleep(TICK_S)


def iniciar():
    global _tarefa
    _tarefa = asyncio.create_task(_loop())


async def encerrar():
    global _tarefa
    if _tarefa:
        _tarefa.cancel()
        _tarefa = None
    for fila in _espera.values():
        for p in fila:
            if not p.futuro.done():
                p.futuro.cancel()
    _espera.clear()
