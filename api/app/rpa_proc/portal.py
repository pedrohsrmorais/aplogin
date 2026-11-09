"""
portal.py
=========
Operações na página "Minhas Autorizações de Acesso" (aba Recebidas), portadas do
src/workflow/workflow_proc.py do RPA Proc Eletrônica — mesmos seletores — para
Playwright assíncrono e HEADLESS (sem tela, sem PyAutoGUI: a sessão vem do aplogin).

IMPORTANTE (do original): as abas Concedidas e Recebidas coexistem no DOM e vários
IDs se repetem (#btn-next-page, div.indices, datatable-body-row...). Todo seletor de
tabela é escopado em <app-tabela-recebidas>.
"""

import asyncio
import base64
import logging
import re
import time
from pathlib import Path

from playwright.async_api import expect

from ..autorizacoes import eh_login

RE_DOC = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{3}\.\d{3}\.\d{3}-\d{2}")
RE_DATA = re.compile(r"\d{2}/\d{2}/\d{4}")
logger = logging.getLogger("rpa_proc.portal")
TEXTOS_BLOQUEIO = ("acessos simultâneos", "acesso simultâneo", "limite de acessos", "erro inesperado")


class SessaoCaiu(RuntimeError):
    pass


class PortalBloqueado(RuntimeError):
    """Equivalente ao AcessoSimultaneoError do RPA (limite de acessos / erro inesperado)."""


async def pausa(s: float):
    await asyncio.sleep(s)


async def checar_pagina(page):
    """Sessão caiu (login) ou tela de bloqueio → exceção (o certificado é interrompido)."""
    if eh_login(page.url):
        raise SessaoCaiu(f"a página foi para o login ({page.url})")
    try:
        texto = (await page.evaluate("() => document.body ? document.body.innerText.slice(0, 4000) : ''")).lower()
    except Exception:
        return
    if any(t in texto for t in TEXTOS_BLOQUEIO) and "recebidas" not in texto:
        raise PortalBloqueado("tela de limite de acessos simultâneos / erro inesperado do portal")


async def abrir_recebidas(page, url: str, timeout_s: int = 45):
    """Abre a página com a sessão e entra na aba Recebidas (passo 4 do RPA)."""
    inicio = time.monotonic()
    logger.debug(f"abrindo {url}")
    resposta = await page.goto(url, wait_until="domcontentloaded", timeout=timeout_s * 1000)
    logger.debug(f"página carregada: HTTP {resposta.status if resposta else '?'} → {page.url} "
                 f"({time.monotonic() - inicio:.1f}s)")
    fim = asyncio.get_running_loop().time() + timeout_s
    aba = None
    while asyncio.get_running_loop().time() < fim:
        if eh_login(page.url):
            raise SessaoCaiu(f"a página foi para o login ({page.url})")
        for loc in (page.locator("span.name", has_text="Recebidas"),
                    page.get_by_role("tab", name=re.compile("Recebidas", re.I))):
            try:
                if await loc.count() and await loc.first.is_visible():
                    aba = loc.first
                    break
            except Exception:
                pass
        if aba:
            break
        await pausa(1)
    if not aba:
        raise RuntimeError("a página não mostrou a aba 'Recebidas'")
    logger.debug(f"aba Recebidas encontrada ({time.monotonic() - inicio:.1f}s) — clicando")
    await aba.click()
    await pausa(2)
    try:
        await escopo(page).locator("datatable-body-row, div.indices").first.wait_for(state="visible", timeout=15000)
    except Exception:
        pass
    await checar_pagina(page)


def escopo(page):
    return page.locator("app-tabela-recebidas").first


async def abrir_filtros(sc):
    botao = sc.locator("#botao-mostrar-filtros-recebidas")
    await botao.wait_for(state="visible", timeout=10000)
    if ((await botao.get_attribute("aria-expanded")) or "").lower() == "false":
        await botao.click()
        await pausa(0.8)


async def selecionar_situacao(page, sc, texto: str):
    """ng-select de Situação; o painel de opções é overlay no <body> (fora do escopo)."""
    sel = sc.locator("#filtro-situacao-recebidas")
    await sel.scroll_into_view_if_needed()
    await sel.locator(".ng-select-container").first.click()
    painel = page.locator("ng-dropdown-panel")
    try:
        await painel.wait_for(state="visible", timeout=4000)
    except Exception:
        await sel.locator(".ng-select-container").first.click()
        await painel.wait_for(state="visible", timeout=4000)
    await painel.get_by_text(texto, exact=True).first.click()
    logger.debug(f"situação selecionada no filtro: {texto}")
    await pausa(0.5)


async def texto_indices(sc) -> str:
    ind = sc.locator("div.indices")
    try:
        if await ind.count():
            return (await ind.first.inner_text()).strip()
    except Exception:
        pass
    return ""


async def ler_indices(sc) -> tuple[int, int, int]:
    m = re.search(r"(\d+)\s*-\s*(\d+)\s+de\s+(\d+)", await texto_indices(sc))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (0, 0, 0)


async def aplicar_filtro(sc) -> tuple[int, int, int]:
    antes = await texto_indices(sc)
    await sc.locator("#botao-filtrar-recebidas").click()
    try:
        await expect(sc.locator("div.indices").first).not_to_have_text(antes, timeout=15000)
    except Exception:
        pass   # pode ser lista vazia ou mesmo total
    await pausa(1.0)
    indices = await ler_indices(sc)
    logger.debug(f"filtro aplicado: contador '{await texto_indices(sc)}' (antes: '{antes}')")
    return indices


async def setar_itens_por_pagina(page, sc, n: int = 100) -> bool:
    sel = sc.locator('br-select:has(input[id$="-ex"])').first
    if not await sel.count():
        return False
    label = sel.locator(".ng-value-label")
    if await label.count() and (await label.first.inner_text()).strip() == str(n):
        return True
    antes = await texto_indices(sc)
    try:
        await sel.locator(".ng-select-container").first.click()
        painel = page.locator("ng-dropdown-panel")
        await painel.wait_for(state="visible", timeout=4000)
        await painel.get_by_text(str(n), exact=True).first.click()
        try:
            await expect(sc.locator("div.indices").first).not_to_have_text(antes, timeout=10000)
        except Exception:
            pass
        await pausa(1.0)
        logger.debug(f"itens por página: {n} (contador '{await texto_indices(sc)}')")
        return True
    except Exception as e:
        logger.warning(f"Falha ao ajustar itens por página para {n}: {e}")
        return False


def linhas(sc):
    return sc.locator("datatable-body-row")


async def chave_da_linha(row) -> tuple[str, str]:
    try:
        txt = await row.inner_text()
    except Exception:
        return ("", "")
    m_doc, m_val = RE_DOC.search(txt), RE_DATA.search(txt)
    return (re.sub(r"\D", "", m_doc.group(0)) if m_doc else "", m_val.group(0) if m_val else "")


async def ha_proxima_pagina(sc) -> bool:
    btn = sc.locator("#btn-next-page")
    if not await btn.count():
        return False
    btn = btn.first
    if await btn.get_attribute("disabled") is not None:
        return False
    if ((await btn.get_attribute("aria-disabled")) or "").lower() == "true":
        return False
    return "disabled" not in ((await btn.get_attribute("class")) or "")


async def avancar_pagina(page, sc) -> bool:
    antes = await texto_indices(sc)
    await sc.locator("#btn-next-page").first.click()
    try:
        await expect(sc.locator("div.indices").first).not_to_have_text(antes, timeout=15000)
    except Exception:
        logger.warning(f"Página não avançou (contador continuou '{antes}').")
        return False
    logger.debug(f"página seguinte: '{antes}' → '{await texto_indices(sc)}'")
    try:
        await page.evaluate("window.scrollTo(0, 0)")
    except Exception:
        pass
    await pausa(1.0)
    return True


_JS_NOME = """el => {
    const link = el.querySelector('a');
    if (link && link.textContent.trim().length > 3) return link.textContent.trim();
    const spans = Array.from(el.querySelectorAll('span, strong'));
    const candidato = spans.find(s => {
        const t = s.textContent.trim();
        return t.length > 5 && !/\\d{2}\\.\\d{3}\\.\\d{3}/.test(t) && !/\\d{2}\\/\\d{2}\\/\\d{4}/.test(t);
    });
    if (candidato) return candidato.textContent.trim();
    return el.textContent.trim().split('\\n')[0].trim();
}"""


async def dados_da_linha(row) -> dict:
    """De quem / CNPJ-CPF / validade, como o _extrair_dados_modal do RPA lê a linha."""
    texto = (await row.inner_text()).strip().replace("\n", " | ")
    m_doc, m_val = RE_DOC.search(texto), RE_DATA.search(texto)
    nome = await row.evaluate(_JS_NOME)
    return {"texto": texto, "documento": m_doc.group(0) if m_doc else "N/A",
            "validade": m_val.group(0) if m_val else "N/A", "nome": nome}


def botao_visualizar(row):
    # Nunca o genérico 'button.circle': o .first pegaria 'Representar' (ver RPA)
    return row.locator("button[aria-label='Visualizar'], button.circle:has(i.fa-file-contract)").first


async def ler_modal(page, row, todos_servicos) -> tuple[str, list[str]]:
    """Em Análise / Cancelada / Expirada: o Visualizar abre um popup na mesma página."""
    btn = botao_visualizar(row)
    if not await btn.count():
        raise RuntimeError("botão 'Visualizar' não encontrado")
    await btn.scroll_into_view_if_needed()
    inicio = time.monotonic()
    await btn.click()
    await pausa(1.5)
    popup = page.locator("div.br-modal, .modal-content").filter(has_text="Autorização")
    await popup.first.wait_for(state="visible", timeout=10000)
    popup = popup.first
    texto = await popup.inner_text()
    lista = []
    if not todos_servicos(texto):
        for li in await popup.locator("ol.lista-sistemas li").all():
            span = li.locator("span").first
            if await span.count():
                t = (await span.inner_text()).strip()
                if t:
                    lista.append(t)
    fechar = popup.locator("#botao-fechar, button:has-text('Fechar'), .br-button.secondary").first
    if await fechar.count() and await fechar.is_visible():
        await fechar.click()
    else:
        await page.keyboard.press("Escape")
    logger.debug(f"modal lido: {len(texto)} caracteres, {len(lista)} serviço(s) na lista "
                 f"({time.monotonic() - inicio:.1f}s)")
    await pausa(1.0)
    return texto, lista


async def capturar_pdf(context, page, row, timeout_s: int = 30) -> bytes | None:
    """Ativa: o Visualizar abre o documento (PDF) em outra aba — no portal, uma URL blob:
    montada a partir de uma resposta de rede. Sem tela, o PDF é pego por qualquer um destes,
    o primeiro que chegar: (1) resposta de rede com o PDF, (2) download (Chromium headless
    baixa PDFs em vez de exibir), (3) fetch da URL da aba nova dentro do navegador."""
    btn = botao_visualizar(row)
    if not await btn.count():
        raise RuntimeError("botão 'Visualizar' não encontrado")
    loop = asyncio.get_running_loop()
    achou: asyncio.Future = loop.create_future()
    tarefas = []

    def entregar(dados: bytes | None, via: str = "?"):
        if dados and dados[:4] == b"%PDF" and not achou.done():
            logger.debug(f"PDF capturado via {via}: {len(dados)} bytes ({time.monotonic() - inicio:.1f}s)")
            achou.set_result(dados)

    async def de_resposta(resp):
        try:
            tipo = (resp.headers.get("content-type") or "").lower()
            if "pdf" in tipo or "octet-stream" in tipo or resp.url.lower().endswith(".pdf"):
                entregar(await resp.body(), f"resposta de rede ({resp.url[:80]})")
        except Exception:
            pass

    async def de_download(download):
        try:
            entregar(Path(await download.path()).read_bytes(), "download")
        except Exception:
            pass

    def ao_responder(resp):
        tarefas.append(asyncio.ensure_future(de_resposta(resp)))

    def ao_baixar(download):
        tarefas.append(asyncio.ensure_future(de_download(download)))

    def ao_abrir(nova):
        nova.on("download", ao_baixar)

    antes = set(context.pages)
    inicio = time.monotonic()
    context.on("response", ao_responder)
    context.on("page", ao_abrir)
    page.on("download", ao_baixar)
    try:
        await btn.scroll_into_view_if_needed()
        await btn.click()
        try:
            return await asyncio.wait_for(asyncio.shield(achou), timeout_s)
        except asyncio.TimeoutError:
            logger.warning(f"PDF não chegou por rede/download em {timeout_s}s — tentando fetch nas abas novas "
                           f"({len([p for p in context.pages if p not in antes])} aba(s))")
        for nova in [p for p in context.pages if p not in antes]:   # (3) fetch dentro da aba nova
            try:
                b64 = await nova.evaluate("""async () => {
                    const r = await fetch(window.location.href); const buf = new Uint8Array(await r.arrayBuffer());
                    let s = ''; for (let i = 0; i < buf.length; i += 0x8000) s += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
                    return btoa(s); }""")
                entregar(base64.b64decode(b64), f"fetch na aba nova ({nova.url[:60]})")
            except Exception:
                pass
        if not achou.done():
            logger.warning("Não foi possível obter os bytes do PDF (nem rede, nem download, nem fetch).")
        return achou.result() if achou.done() else None
    finally:
        context.remove_listener("response", ao_responder)
        context.remove_listener("page", ao_abrir)
        page.remove_listener("download", ao_baixar)
        for t in tarefas:
            t.cancel()
        for nova in [p for p in context.pages if p not in antes]:
            try:
                await nova.close()
            except Exception:
                pass
        try:
            await page.bring_to_front()
        except Exception:
            pass


async def abrir_validacao(page, row):
    """Clica em 'Validar' na linha e devolve o botão de confirmação (ou None).
    Quem chama decide confirmar (só CNPJ, só depois do registro salvo) ou cancelar."""
    btn = row.locator("button[aria-label='Validar'], button.circle:has(i.fa-check)").first
    if not await btn.count():
        logger.warning("botão 'Validar' não encontrado na linha")
        return None
    logger.debug("clicando em Validar")
    await btn.click()
    await pausa(1.5)
    confirmar = page.locator("#botao-confirmar-acao-validar, button:has-text('Confirmar')").first
    return confirmar if await confirmar.count() else None
