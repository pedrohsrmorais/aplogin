"""
autorizacoes.py
===============
Lê a página "Minhas Autorizações de Acesso" da Receita Federal
(servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes)
e extrai a tabela da aba "Recebidas": De Quem · CPF/CNPJ · Validade · Situação.

A página é um SPA Angular (padrão gov.br): a tabela só existe depois que o JS
monta a tela, por isso a leitura é feita num navegador de verdade (Playwright).

Seletores pensados para o HTML atual (br-tab-set, datatable-body-row/-cell,
paginação gov.br), com alternativas genéricas (role=tab/row/cell, table/tr/td)
e leitura das colunas pelo cabeçalho OU pelo formato do conteúdo (CNPJ, data).
Se a Receita mudar a página, o HTML lido fica em DATA_DIR/html/<id>.html
(GET /api/sessions/<id>/html) para ajustar os seletores daqui.

LIMITE DE 100: sem filtro, o portal mostra só "as últimas 100 autorizações" ("Use o filtro
para buscar mais"). Ler a lista sem filtro, com qualquer paginação, nunca passa de 100. Por
isso, depois da leitura sem filtro, a leitura completa (LEITURA_COMPLETA=1) filtra a aba
Recebidas por CADA Situação, como o rpa_proc_eletronica faz — Exibir 100, todas as
páginas — e junta tudo. Os seletores do filtro/paginação são os do RPA (rpa_proc/portal.py).
"""

import asyncio
import logging
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from . import config
from .certificados import formatar_documento, so_digitos

logger = logging.getLogger("autorizacoes")

RE_RECEBIDAS = re.compile(r"Recebidas", re.I)
RE_DOC       = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{3}\.\d{3}\.\d{3}-\d{2}|\b\d{14}\b|\b\d{11}\b")
RE_CNPJ      = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")
RE_DATA      = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")
SITUACOES    = ("ativa", "expirada", "cancelada", "revogada", "pendente", "suspensa", "vencida", "inativa",
                "em analise")

ESPERA_TABELA_S = 20   # depois de clicar em "Recebidas"
ESPERA_PAGINA_S = 10   # depois de clicar em "próxima página"


ROTULOS_SEM_FILTRO = re.compile(r"^\s*(todas?|todos|selecione.*)\s*$", re.I)
# Situações do filtro do portal (se não der para ler as opções do ng-select na hora)
SITUACOES_FILTRO = ("Em Análise", "Ativa", "Aprovada", "Cancelada", "Rejeitada", "Expirada")


@dataclass
class Leitura:
    estado: str                      # ok | login | sem_aba | erro
    url: str = ""
    detalhe: str = ""
    recebidas: list = field(default_factory=list)
    paginas: int = 0
    titular_cnpj: str | None = None
    html: str = ""
    completa: bool | None = None     # True = leu todas as situações; False = parcial; None = sem filtro (≤ 100)
    por_situacao: dict = field(default_factory=dict)   # situação → {"total": do contador, "lidos": lidos}


# ── JS executado na página ────────────────────────────────────────────────────

_JS_VISIVEL = """
const visivel = el => {
  if (!el) return false;
  const r = el.getBoundingClientRect(), s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
};
const limpa = t => (t || '').replace(/\\s+/g, ' ').trim();
"""

JS_EXTRAIR = "(raiz) => {" + _JS_VISIVEL + """
  const base = (raiz && document.querySelector(raiz)) || document;
  const textoCelula = c => {
    const comTitulo = c.querySelector('span[title], div[title]');
    const titulo = comTitulo ? limpa(comTitulo.getAttribute('title')) : '';
    const txt = limpa(c.innerText);
    return titulo && titulo.length >= txt.length ? titulo : txt;
  };
  const cabecalho = [...base.querySelectorAll('datatable-header-cell, [role="columnheader"], thead th')]
    .filter(visivel).map(h => limpa(h.innerText));
  const linhas = [], vistas = new Set();
  for (const row of base.querySelectorAll('datatable-body-row, [role="row"], tbody tr')) {
    if (!visivel(row)) continue;
    const todas = [...row.querySelectorAll('datatable-body-cell, [role="cell"], [role="gridcell"], td')];
    const celulas = todas.filter(c => !todas.some(o => o !== c && o.contains(c)));   // sem aninhadas
    if (!celulas.length) continue;
    const textos = celulas.map(textoCelula);
    const chave = textos.join('|');
    if (vistas.has(chave)) continue;
    vistas.add(chave);
    linhas.push(textos);
  }
  const corpo = document.body ? document.body.innerText : '';
  const vazio = /nenhum (registro|resultado|item)|nenhuma autoriza|n[ãa]o h[áa] (registros|autoriza)/i.test(corpo);
  return { cabecalho, linhas, vazio };
}"""

JS_ABA_ATIVA = "() => {" + _JS_VISIVEL + """
  const abas = [...document.querySelectorAll('[role="tab"], br-tab-set li, .br-tab li, .tab-nav li, .tab-item')]
    .filter(el => visivel(el) && /Recebidas/i.test(el.innerText || ''));
  return abas.some(a => {
    const alvos = [a, a.closest('li'), a.querySelector('button, a, [role="tab"]')].filter(Boolean);
    return alvos.some(el => el.getAttribute('aria-selected') === 'true' ||
                            /(^|\\s)(active|is-active|selected)(\\s|$)/.test(el.className || ''));
  });
}"""

JS_PROXIMA = "() => {" + _JS_VISIVEL + """
  const rotulo = b => ((b.getAttribute('aria-label') || '') + ' ' + (b.getAttribute('title') || '') + ' ' +
                       (b.innerText || '')).toLowerCase();
  const botoes = [...document.querySelectorAll('button, a[role="button"], [role="button"]')].filter(visivel);
  let alvo = botoes.find(b => /(pr[óo]xima|seguinte|next|avan[çc]ar)/.test(rotulo(b)));
  if (!alvo) {
    const icone = [...document.querySelectorAll('.fa-angle-right, .fa-chevron-right, [class*="angle-right"], [class*="chevron-right"]')]
      .find(visivel);
    alvo = icone && icone.closest('button, [role="button"], a');
  }
  if (!alvo) return 'sem_botao';
  if (alvo.disabled || alvo.getAttribute('aria-disabled') === 'true' || /disabled/.test(alvo.className || ''))
    return 'desabilitado';
  alvo.click();
  return 'clicou';
}"""


# ── Interpretação das linhas ──────────────────────────────────────────────────

def _norm(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t).strip().lower()


def _mapear_colunas(cabecalho: list[str]) -> dict:
    colunas = {}
    for i, h in enumerate(cabecalho):
        n = _norm(h)
        if "de quem" in n or n in ("nome", "outorgante"):
            colunas.setdefault("nome", i)
        elif "cpf" in n or "cnpj" in n:
            colunas.setdefault("documento", i)
        elif "validade" in n:
            colunas.setdefault("validade", i)
        elif "situacao" in n or n == "status":
            colunas.setdefault("situacao", i)
    return colunas


def interpretar(cabecalho: list[str], linhas: list[list[str]]) -> list[dict]:
    """Transforma as células em registros. Usa o cabeçalho quando as colunas batem
    e, se não, reconhece cada campo pelo formato (CNPJ/CPF, data, situação)."""
    colunas = _mapear_colunas(cabecalho)
    registros = []
    for celulas in linhas:
        alinhado = len(cabecalho) == len(celulas)

        def col(chave):
            i = colunas.get(chave)
            return celulas[i] if alinhado and i is not None else None

        doc = col("documento")
        if not doc or not RE_DOC.search(doc):
            doc = next((c for c in celulas if RE_DOC.search(c)), None)
        if not doc:
            continue
        doc     = RE_DOC.search(doc).group(0)
        i_doc   = next(i for i, c in enumerate(celulas) if doc in c)

        nome = col("nome")
        if not nome:
            nome = next((c for c in reversed(celulas[:i_doc]) if c and not RE_DOC.search(c)), "")

        validade = col("validade")
        m = RE_DATA.search(validade or "") or next(
            (RE_DATA.search(c) for c in celulas[i_doc + 1:] if RE_DATA.search(c)), None)
        validade = m.group(0) if m else None

        situacao = col("situacao")
        if not situacao:
            situacao = next((c for c in celulas[i_doc + 1:] if _norm(c) in SITUACOES), None)

        digitos = so_digitos(doc)
        registros.append({
            "nome":              nome,
            "documento":         formatar_documento(digitos),
            "documento_digitos": digitos,
            "tipo":              "CNPJ" if len(digitos) == 14 else "CPF",
            "validade":          validade,
            "validade_iso":      datetime.strptime(validade, "%d/%m/%Y").date().isoformat() if validade else None,
            "situacao":          situacao,
        })
    return registros


# ── Navegação ─────────────────────────────────────────────────────────────────

def eh_login(url: str) -> bool:
    """Caiu no login (gov.br / tela de autenticação) = sessão não vale mais."""
    p = urlparse(url or "")
    host, caminho = (p.hostname or "").lower(), p.path.lower()
    return host.endswith("acesso.gov.br") or any(x in caminho for x in ("login", "autenticacao", "logout"))


async def _aba_recebidas(page):
    candidatos = (
        page.get_by_role("tab", name=RE_RECEBIDAS),
        page.locator("br-tab-set li, .br-tab li, .tab-nav li, .tab-item").filter(has_text=RE_RECEBIDAS),
        page.get_by_text(RE_RECEBIDAS),
    )
    for loc in candidatos:
        for i in range(await loc.count()):
            el = loc.nth(i)
            if await el.is_visible():
                return el
    return None


async def _aguardar_pagina(page) -> tuple[str, object]:
    """Espera a página montar. Retorna ("ok", aba) | ("login", None) | ("sem_aba", None)."""
    fim = time.monotonic() + config.NAV_TIMEOUT_S
    while time.monotonic() < fim:
        if eh_login(page.url):
            return "login", None
        try:
            aba = await _aba_recebidas(page)
            if aba is not None:
                return "ok", aba
        except Exception:
            pass   # contexto trocou no meio de um redirecionamento
        await asyncio.sleep(1)
    return ("login" if eh_login(page.url) else "sem_aba"), None


def _assinatura(dados: dict) -> str:
    return "\n".join("|".join(l) for l in dados["linhas"])


async def _aguardar_tabela(page, antes: str) -> dict:
    """Depois do clique em "Recebidas": espera a tabela trocar de conteúdo e estabilizar."""
    inicio = time.monotonic()
    anterior = None
    while True:
        dados = await page.evaluate(JS_EXTRAIR)
        assinatura = _assinatura(dados)
        decorrido = time.monotonic() - inicio
        trocou = assinatura != antes or decorrido > 5
        pronto = dados["linhas"] or dados["vazio"]
        if trocou and pronto and assinatura == anterior:
            return dados
        if decorrido > ESPERA_TABELA_S:
            return dados
        anterior = assinatura
        await asyncio.sleep(1)


def _titular(texto: str) -> str | None:
    """CNPJ logado: o cabeçalho (antes do título 'Minhas Autorizações') mostra 'Nome / CNPJ'."""
    corte = texto.find("Minhas Autoriza")
    cabecalho = texto[:corte] if corte > 0 else ""
    m = RE_CNPJ.findall(cabecalho)
    return so_digitos(m[-1]) if m else None


async def ler_recebidas(page) -> Leitura:
    """Abre a página de autorizações, entra em "Recebidas" e lê todas as páginas da tabela."""
    try:
        await page.goto(config.URL_AUTORIZACOES, wait_until="domcontentloaded",
                        timeout=config.NAV_TIMEOUT_S * 1000)
    except Exception as e:
        if not eh_login(page.url):
            return Leitura("erro", page.url, f"falha ao abrir a página: {e}")

    estado, aba = await _aguardar_pagina(page)
    if estado != "ok":
        detalhe = ("redirecionou para o login" if estado == "login"
                   else "a página não mostrou a aba 'Recebidas'")
        return Leitura(estado, page.url, detalhe, html=await _html(page))

    antes = _assinatura(await page.evaluate(JS_EXTRAIR))
    await aba.click()
    for _ in range(10):
        if await page.evaluate(JS_ABA_ATIVA):
            break
        await asyncio.sleep(0.5)
    dados = await _aguardar_tabela(page, antes)

    titular = _titular(await page.evaluate("() => document.body ? document.body.innerText : ''"))
    registros: dict[tuple, dict] = {}
    paginas = 0
    while True:
        paginas += 1
        novos = 0
        for r in interpretar(dados["cabecalho"], dados["linhas"]):
            chave = (r["documento_digitos"], r["validade"], r["situacao"], r["nome"])
            if chave not in registros:
                registros[chave] = r
                novos += 1
        if paginas >= config.MAX_PAGINAS or (paginas > 1 and novos == 0):
            break
        if await page.evaluate(JS_PROXIMA) != "clicou":
            break
        antes, fim = _assinatura(dados), time.monotonic() + ESPERA_PAGINA_S
        while time.monotonic() < fim:
            await asyncio.sleep(1)
            dados = await page.evaluate(JS_EXTRAIR)
            if _assinatura(dados) != antes:
                await asyncio.sleep(0.5)
                dados = await page.evaluate(JS_EXTRAIR)
                break
        else:
            break   # a tabela não mudou: era a última página

    leitura = Leitura("ok", page.url, recebidas=list(registros.values()), paginas=paginas, titular_cnpj=titular)
    if config.LEITURA_COMPLETA:
        await _completar_por_situacao(page, leitura, registros)
    leitura.html = await _html(page)
    return leitura


# ── Leitura completa (passa do limite de 100 da lista sem filtro) ─────────────

async def _opcoes_situacao(page, sc) -> list[str]:
    """Rótulos do ng-select de Situação (sem 'Todas'/'Selecione'). Se não der para ler,
    usa SITUACOES_FILTRO."""
    rotulos = []
    try:
        sel = sc.locator("#filtro-situacao-recebidas")
        await sel.scroll_into_view_if_needed()
        await sel.locator(".ng-select-container").first.click()
        painel = page.locator("ng-dropdown-panel")
        await painel.first.wait_for(state="visible", timeout=4000)
        opcoes = painel.first.locator(".ng-option")
        if not await opcoes.count():
            opcoes = painel.first.locator(":scope > div, :scope > * > div")
        for t in await opcoes.all_inner_texts():
            t = " ".join(t.split())
            if t and not ROTULOS_SEM_FILTRO.match(t) and t not in rotulos:
                rotulos.append(t)
        await page.keyboard.press("Escape")
        if await painel.count():                   # alguns ng-select não fecham com Escape
            await sel.locator(".ng-select-container").first.click()
    except Exception as e:
        logger.debug(f"opções do filtro de Situação não lidas ({e}); usando a lista padrão")
    return rotulos or list(SITUACOES_FILTRO)


async def _completar_por_situacao(page, leitura: Leitura, registros: dict):
    """Filtra a aba Recebidas por cada Situação (100 por página, todas as páginas) e soma ao
    que a leitura sem filtro já trouxe. Sem os controles do filtro, deixa a leitura como está."""
    from .rpa_proc import portal      # import tardio: o portal importa eh_login deste módulo

    sc = portal.escopo(page)
    try:
        if not await sc.count() or not await sc.locator("#botao-mostrar-filtros-recebidas").count():
            return
    except Exception:
        return
    inicio = time.monotonic()
    completa = True
    try:
        await portal.abrir_filtros(sc)
        situacoes = await _opcoes_situacao(page, sc)
        for situacao in situacoes:
            try:
                await portal.selecionar_situacao(page, sc, situacao)
            except Exception:
                logger.debug(f"situação '{situacao}' não existe no filtro — pulada")
                continue
            _de, _ate, total = await portal.aplicar_filtro(sc)
            vistos = set()
            if total:
                await portal.setar_itens_por_pagina(page, sc, 100)
            pagina = 0
            while total:
                pagina += 1
                leitura.paginas += 1
                dados = await page.evaluate(JS_EXTRAIR, "app-tabela-recebidas")
                for r in interpretar(dados["cabecalho"], dados["linhas"]):
                    r["situacao"] = r["situacao"] or situacao
                    chave = (r["documento_digitos"], r["validade"], r["situacao"], r["nome"])
                    vistos.add(chave)
                    registros.setdefault(chave, r)
                _de, ate, tot = await portal.ler_indices(sc)
                # O contador "X-Y de TOTAL" manda: se ainda falta, tenta avançar mesmo que o botão
                # pareça desabilitado (seletores do botão mudam mais que o contador).
                ha_mais = await portal.ha_proxima_pagina(sc) or (tot and ate < tot)
                if pagina >= config.MAX_PAGINAS or not ha_mais:
                    break
                try:
                    if not await portal.avancar_pagina(page, sc):
                        break
                except Exception as e:
                    logger.warning(f"leitura por situação '{situacao}': não avançou da página {pagina}: {e}")
                    break
            leitura.por_situacao[situacao] = {"total": total, "lidos": len(vistos)}
            if len(vistos) < total:
                completa = False
                logger.warning(f"leitura por situação '{situacao}': {len(vistos)} de {total} lidos "
                               f"(parou na página {pagina})")
    except Exception as e:
        completa = False
        leitura.detalhe = f"leitura por situação incompleta: {e}"
        logger.warning(f"leitura por situação interrompida: {e}")
    leitura.recebidas = list(registros.values())
    leitura.completa = completa
    resumo = ", ".join(f"{k}: {v['lidos']}/{v['total']}" for k, v in leitura.por_situacao.items())
    logger.info(f"leitura completa por situação: {len(leitura.recebidas)} autorizações ({resumo}) "
                f"em {time.monotonic() - inicio:.0f}s" + ("" if completa else " — INCOMPLETA"))


async def _html(page) -> str:
    try:
        return await page.content()
    except Exception:
        return ""
