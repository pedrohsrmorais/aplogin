"""
test_leitura_completa.py
========================
O limite de 100 do portal: sem filtro, a aba Recebidas mostra só "as últimas 100
autorizações". A leitura do aplogin (autorizacoes.ler_recebidas) tem que filtrar por
Situação e percorrer todas as páginas de cada uma.

Usa a réplica do portal de procurações (mock_procuracoes.py) com o limite sem filtro em 4
e 25 Expiradas a mais (5 linhas por página → várias páginas por situação).
"""

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

AQUI = Path(__file__).parent
sys.path.insert(0, str(AQUI.parent))

from app import autorizacoes, config  # noqa: E402

PORTA = 8767
URL = f"http://127.0.0.1:{PORTA}/servico/autorizacoes/minhas-autorizacoes"
TOTAL = 8 + 25                       # itens base do mock + extras
COOKIE = {"name": "sessao", "value": "valida", "domain": "127.0.0.1", "path": "/"}


@pytest.fixture(scope="module")
def mock():
    env = {**os.environ, "MOCK_LIMITE_SEM_FILTRO": "4", "MOCK_EXTRA": "25", "MOCK_PAGINA_MAX": "5"}
    proc = subprocess.Popen([sys.executable, str(AQUI / "mock_procuracoes.py"), str(PORTA)], env=env)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", PORTA), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    yield
    proc.terminate()


async def _ler(completa: bool):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=config.CHROMIUM_PATH)
        ctx = await browser.new_context(viewport={"width": 1366, "height": 900})
        await ctx.add_cookies([COOKIE])
        ctx.set_default_timeout(15000)
        page = await ctx.new_page()
        try:
            return await autorizacoes.ler_recebidas(page)
        finally:
            await browser.close()


def test_sem_filtro_para_no_limite(mock, monkeypatch):
    monkeypatch.setattr(config, "URL_AUTORIZACOES", URL)
    monkeypatch.setattr(config, "LEITURA_COMPLETA", False)
    leitura = asyncio.run(_ler(False))
    assert leitura.estado == "ok"
    assert len(leitura.recebidas) == 4          # o problema: só as "últimas N"
    assert leitura.completa is None


def test_leitura_completa_passa_do_limite(mock, monkeypatch):
    monkeypatch.setattr(config, "URL_AUTORIZACOES", URL)
    monkeypatch.setattr(config, "LEITURA_COMPLETA", True)
    leitura = asyncio.run(_ler(True))
    assert leitura.estado == "ok" and leitura.completa is True
    docs = {r["documento_digitos"] for r in leitura.recebidas}
    assert len(docs) == TOTAL
    assert "11111111000111" in docs and "90024000000124" in docs     # primeiro item e último extra
    assert leitura.por_situacao["Expirada"] == {"total": 26, "lidos": 26}
    assert leitura.por_situacao["Ativa"]["lidos"] == leitura.por_situacao["Ativa"]["total"] == 5   # 2 da DELTA
    assert {r["situacao"] for r in leitura.recebidas} == {"Em Análise", "Ativa", "Expirada", "Cancelada"}
