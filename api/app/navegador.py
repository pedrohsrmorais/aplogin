"""
navegador.py
============
Um Chromium headless (Playwright) aberto junto com a API. Cada verificação de
sessão ganha um contexto próprio (cookies isolados) que é fechado no final.
"""

import asyncio
import logging
import json
from contextlib import asynccontextmanager

from playwright.async_api import Browser, Playwright, async_playwright

from . import config

_pw: Playwright | None = None
_browser: Browser | None = None
_lock = asyncio.Lock()
_semaforo: asyncio.Semaphore | None = None

ARGS = [
    "--disable-dev-shm-usage",                       # /dev/shm pequeno dentro do Docker
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
]


async def _browser_vivo() -> Browser:
    global _pw, _browser
    async with _lock:
        if _browser is None or not _browser.is_connected():
            if _pw is None:
                _pw = await async_playwright().start()
            _browser = await _pw.chromium.launch(
                headless=config.HEADLESS, executable_path=config.CHROMIUM_PATH, args=ARGS,
            )
        return _browser


async def iniciar():
    global _semaforo
    _semaforo = asyncio.Semaphore(max(1, config.MAX_PARALELO))
    await _browser_vivo()


async def encerrar():
    """Fecha o navegador ao desligar a API. Erro aqui (ex.: driver já encerrado) só vai para o log."""
    global _pw, _browser
    for nome, fechar in (("navegador", _browser.close if _browser else None), ("playwright", _pw.stop if _pw else None)):
        if fechar:
            try:
                await fechar()
            except Exception as e:
                logging.getLogger("api").warning(f"Ao desligar, falha ao fechar o {nome}: {e}")
    _browser = _pw = None


def _script_session_storage(origin: str, dados: dict) -> str:
    """sessionStorage não entra no storage_state do Playwright: é restaurado por init script."""
    return (
        "(() => { const origem = %s, dados = %s;"
        " if (location.origin !== origem) return;"
        " for (const [k, v] of Object.entries(dados))"
        "   if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })();"
        % (json.dumps(origin), json.dumps(dados))
    )


async def criar_contexto(browser: Browser, sessao: dict):
    """Contexto com os cookies/storage/user agent capturados no login do app desktop.
    Usado aqui e pelo RPA Proc (que tem navegador próprio)."""
    origin  = sessao.get("origin")
    storage = {"cookies": sessao.get("cookies") or [], "origins": []}
    if origin and sessao.get("local_storage"):
        storage["origins"].append({
            "origin": origin,
            "localStorage": [{"name": k, "value": str(v)} for k, v in sessao["local_storage"].items()],
        })
    ctx = await browser.new_context(
        storage_state=storage,
        user_agent=sessao.get("user_agent") or config.USER_AGENT_PADRAO,
        locale="pt-BR",
        timezone_id="America/Sao_Paulo",
        viewport={"width": 1366, "height": 900},
        accept_downloads=True,
    )
    ctx.set_default_timeout(config.NAV_TIMEOUT_S * 1000)
    if origin and sessao.get("session_storage"):
        await ctx.add_init_script(_script_session_storage(origin, sessao["session_storage"]))
    return ctx


@asynccontextmanager
async def contexto_da_sessao(sessao: dict):
    """Contexto do Chromium com os cookies/storage capturados no login do app desktop."""
    if _semaforo is None:
        await iniciar()
    async with _semaforo:
        browser = await _browser_vivo()
        ctx = await criar_contexto(browser, sessao)
        try:
            yield ctx
        finally:
            await ctx.close()
