"""
google_status.py
================
Diz se uma SESSÃO GOOGLE está ativa: abre a página da sessão (a URL onde ela foi capturada, padrão
URL_SESSOES_GOOGLE) no Chromium da API, com os cookies/storage/user agent dela, do mesmo jeito que as
sessões de certificado são abertas (navegador.contexto_da_sessao).

Como não há login, "ativa" quer dizer: a página abriu (HTTP < 400).
    abriu                         → active (e guarda os cookies/storage renovados pela visita)
    o portal respondeu HTTP 4xx/5xx → inactive (o motivo fica em "motivo")
    falha nossa (rede, timeout)   → não condena a sessão: anota em "ultimo_erro"

Sessão OCUPADA não é verificada: quem está com ela é quem a usa. Enquanto uma sessão está sendo
verificada, ela não é entregue em reservas (google_reservas consulta em_verificacao()).
"""

import asyncio
import logging
from urllib.parse import urlparse

from . import config, google_store, navegador

logger = logging.getLogger("sessoes_google")

ESPERA_ASSENTAR_S = 2          # depois do "load": deixa a página terminar de gravar cookies/storage

_locks: dict[int, asyncio.Lock] = {}
_agendadas: set[int] = set()
_tarefas: set[asyncio.Task] = set()


def nome(sessao: int) -> str:
    return f"Google · sessão {int(sessao)}"


def tem_cookies(sessao: dict | None) -> bool:
    return bool(sessao and sessao.get("cookies"))


def url_da_sessao(sessao: dict) -> str:
    return sessao.get("url") or config.URL_SESSOES_GOOGLE


def em_verificacao(sessao: int) -> bool:
    n = int(sessao)
    return n in _agendadas or (n in _locks and _locks[n].locked())


def _lock(n: int) -> asyncio.Lock:
    return _locks.setdefault(n, asyncio.Lock())


def agendar(sessao: int, ao_concluir=None):
    """Verifica em segundo plano. Já conta como "em verificação" (não é entregue) desde agora."""
    n = int(sessao)
    _agendadas.add(n)

    async def rodar():
        try:
            r = await verificar(n)
            if ao_concluir:
                ao_concluir(n, r)
        except Exception:
            logger.exception(f"[{nome(n)}] falha na verificação em segundo plano")
        finally:
            _agendadas.discard(n)

    tarefa = asyncio.create_task(rodar())
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)


async def _visitar(sessao: dict) -> dict:
    """Abre a página com a sessão. Retorna estado ("ok" | "http" | "erro"), url final, status HTTP,
    html, cookies e storage depois da visita."""
    url = url_da_sessao(sessao)
    origin = sessao.get("origin")
    async with navegador.contexto_da_sessao(sessao) as ctx:
        page = await ctx.new_page()
        resposta = await page.goto(url, wait_until="domcontentloaded", timeout=config.NAV_TIMEOUT_S * 1000)
        try:
            await page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
        await asyncio.sleep(ESPERA_ASSENTAR_S)
        codigo = resposta.status if resposta else None
        visita = {"estado": "http" if codigo and codigo >= 400 else "ok", "url": page.url, "http": codigo,
                  "html": await page.content(), "cookies": await ctx.cookies(), "local": None, "sessao": None}
        if origin and page.url.startswith(origin):
            try:
                dados = await page.evaluate(
                    "() => ({ l: Object.assign({}, localStorage), s: Object.assign({}, sessionStorage) })")
                visita["local"], visita["sessao"] = dados["l"], dados["s"]
            except Exception:
                pass
        return visita


async def verificar(sessao_n: int, max_idade_s: int = 0) -> dict | None:
    """Abre a página com a sessão e grava o status. Sessão ocupada ou que não existe volta como está."""
    n = int(sessao_n)
    async with _lock(n):
        _agendadas.discard(n)
        sessao = google_store.ler(n)
        if not sessao or sessao.get("status") == "busy" or not tem_cookies(sessao):
            return sessao
        idade = google_store.idade_s(sessao.get("last_check_at"))
        if max_idade_s and idade is not None and idade <= max_idade_s:
            return sessao

        captura_lida = sessao.get("logged_in_at")
        try:
            visita = await _visitar(sessao)
        except Exception as e:
            logger.warning(f"[{nome(n)}] não abriu a página: {e}")
            visita = {"estado": "erro", "url": None, "http": None, "html": None, "detalhe": str(e).splitlines()[0][:300]}

        atual = google_store.ler(n)            # relê: pode ter sido recapturada ou reservada enquanto carregava
        if not atual or atual.get("logged_in_at") != captura_lida or atual.get("status") == "busy":
            return atual

        atual.update({"last_check_at": google_store.agora_iso(), "check_url": visita.get("url"),
                      "check_http": visita.get("http")})
        if visita["estado"] == "erro":
            atual["ultimo_erro"] = f"falha ao abrir a página: {visita.get('detalhe')}"
            if atual.get("status") != "active":
                atual.update({"status": "inactive", "motivo": atual["ultimo_erro"]})
        elif visita["estado"] == "http":
            atual.update({"status": "inactive", "ultimo_erro": None,
                          "motivo": f"o portal respondeu HTTP {visita['http']} em {visita['url']}"})
        else:
            atual.update({"status": "active", "motivo": None, "ultimo_erro": None})
            if visita.get("cookies"):
                atual["cookies"] = visita["cookies"]
            if visita.get("local") is not None:
                atual["local_storage"] = visita["local"]
            if visita.get("sessao") is not None:
                atual["session_storage"] = visita["sessao"]
            esperado = urlparse(url_da_sessao(atual)).hostname
            final = urlparse(visita.get("url") or "").hostname
            if esperado and final and final != esperado:
                atual["motivo"] = f"aviso: a página abriu em outro endereço ({visita['url']})"
        google_store.gravar(n, atual)
        if visita.get("html"):
            google_store.gravar_html(n, visita["html"])

        logger.info(f"[{nome(n)}] {atual['status']}" + (f" | {atual.get('motivo')}" if atual.get("motivo") else ""))
        return atual


async def verificar_varias(ids: list[int], ao_concluir=None) -> dict[int, dict]:
    """Verifica as sessões pedidas (o navegador limita quantas ao mesmo tempo: MAX_PARALELO)."""
    async def uma(n):
        r = await verificar(n)
        if ao_concluir:
            ao_concluir(n, r)
        return r

    resultados = await asyncio.gather(*(uma(n) for n in ids))
    return dict(zip(ids, resultados))


def ids(so_ativas: bool = False) -> list[int]:
    """Sessões Google que existem. so_ativas = só as ativas e livres (session renewer)."""
    lista = google_store.ids()
    if so_ativas:
        lista = [n for n in lista if (google_store.ler(n) or {}).get("status") == "active"]
    return lista
