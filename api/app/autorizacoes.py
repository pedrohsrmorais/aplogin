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
"""

import asyncio
import re
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from . import config
from .certificados import formatar_documento, so_digitos

RE_RECEBIDAS = re.compile(r"Recebidas", re.I)
RE_DOC       = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{3}\.\d{3}\.\d{3}-\d{2}|\b\d{14}\b|\b\d{11}\b")
RE_CNPJ      = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")
RE_DATA      = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")
SITUACOES    = ("ativa", "expirada", "cancelada", "revogada", "pendente", "suspensa", "vencida", "inativa",
                "em analise")

ESPERA_TABELA_S = 20   # depois de clicar em "Recebidas" (no mínimo; vale também config.ESPERA_INATIVA_S)
ESPERA_PAGINA_S = 10   # depois de clicar em "próxima página"


@dataclass
class Leitura:
    estado: str                      # ok | login | sem_aba | erro
    url: str = ""
    detalhe: str = ""
    recebidas: list = field(default_factory=list)
    paginas: int = 0
    titular_cnpj: str | None = None
    html: str = ""


# ── JS executado na página ────────────────────────────────────────────────────

_JS_VISIVEL = """
const visivel = el => {
  if (!el) return false;
  const r = el.getBoundingClientRect(), s = getComputedStyle(el);
  return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
};
const limpa = t => (t || '').replace(/\\s+/g, ' ').trim();
"""

JS_EXTRAIR = "() => {" + _JS_VISIVEL + """
  const textoCelula = c => {
    const comTitulo = c.querySelector('span[title], div[title]');
    const titulo = comTitulo ? limpa(comTitulo.getAttribute('title')) : '';
    const txt = limpa(c.innerText);
    return titulo && titulo.length >= txt.length ? titulo : txt;
  };
  const cabecalho = [...document.querySelectorAll('datatable-header-cell, [role="columnheader"], thead th')]
    .filter(visivel).map(h => limpa(h.innerText));
  const linhas = [], vistas = new Set();
  for (const row of document.querySelectorAll('datatable-body-row, [role="row"], tbody tr')) {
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


async def _aguardar_pagina(page, prazo: float) -> tuple[str, object]:
    """Espera a página montar. Retorna ("ok", aba) | ("login", None) | ("sem_aba", None).
    Passar pelo login não encerra a espera antes do prazo: o gov.br às vezes redireciona
    para o login e volta sozinho para a página já logada."""
    fim = max(time.monotonic() + config.NAV_TIMEOUT_S, prazo)
    while time.monotonic() < fim:
        if eh_login(page.url) and time.monotonic() >= prazo:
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


async def _aguardar_tabela(page, antes: str, prazo: float) -> dict:
    """Depois do clique em "Recebidas": espera a tabela trazer algum CNPJ/CPF e estabilizar.
    Tabela vazia (ou "nenhum registro", que a página mostra enquanto carrega) só é aceita
    depois do prazo: até lá, continua esperando."""
    inicio = time.monotonic()
    limite = max(inicio + ESPERA_TABELA_S, prazo)
    anterior = None
    dados = {"cabecalho": [], "linhas": [], "vazio": False}
    while True:
        try:
            dados = await page.evaluate(JS_EXTRAIR)
        except Exception:
            pass   # a página recarregou no meio da leitura: tenta de novo no próximo segundo
        assinatura = _assinatura(dados)
        trocou = assinatura != antes or time.monotonic() - inicio > 5
        tem_registro = bool(interpretar(dados["cabecalho"], dados["linhas"]))
        if trocou and tem_registro and assinatura == anterior:
            return dados
        if time.monotonic() > limite:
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
    """Abre a página de autorizações, entra em "Recebidas" e lê todas as páginas da tabela.
    Só conclui que a sessão não serve (login / sem aba / tabela vazia) depois de insistir
    por config.ESPERA_INATIVA_S: a página da Receita às vezes demora a montar."""
    prazo = time.monotonic() + config.ESPERA_INATIVA_S
    try:
        await page.goto(config.URL_AUTORIZACOES, wait_until="domcontentloaded",
                        timeout=config.NAV_TIMEOUT_S * 1000)
    except Exception as e:
        if not eh_login(page.url):
            return Leitura("erro", page.url, f"falha ao abrir a página: {e}")

    estado, aba = await _aguardar_pagina(page, prazo)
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
    dados = await _aguardar_tabela(page, antes, prazo)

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

    return Leitura("ok", page.url, recebidas=list(registros.values()), paginas=paginas,
                   titular_cnpj=titular, html=await _html(page))


async def _html(page) -> str:
    try:
        return await page.content()
    except Exception:
        return ""
