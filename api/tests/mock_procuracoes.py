"""
mock_procuracoes.py
===================
Réplica local do portal de procurações (aba Recebidas) com a estrutura que o RPA Proc
Eletrônica usa, para testar o RPA Proc do aplogin sem a Receita:

  - abas Concedidas/Recebidas (span.name) com as duas tabelas no DOM e IDs repetidos
    (#btn-next-page, div.indices) — o robô tem que escopar em <app-tabela-recebidas>
  - filtro de Situação em ng-select (painel <ng-dropdown-panel> no <body>), "Exibir" 10/20/50/100
  - no máximo PAGINA_MAX linhas por página (força a paginação mesmo com 100)
  - Visualizar: modal (Em Análise/Expirada/Cancelada) ou PDF via fetch + URL blob: (Ativa)
  - Validar → Confirmar (#botao-confirmar-acao-validar) → POST /api/validar/<doc> (vira Ativa)
  - armadilhas: botão 'Representar' ANTES do 'Visualizar' nas Ativas; PDF sem texto; CPF em análise
  - sem o cookie sessao=valida → /login
  - MOCK_LIMITE_SEM_FILTRO=N: sem filtro de Situação a lista mostra só as últimas N, como o portal
    ("Abaixo estão as últimas 100 autorizações. Use o filtro para buscar mais.")
  - MOCK_EXTRA=N: mais N procurações Expiradas geradas (para passar do limite e paginar)
  - MOCK_PAGINA_MAX=N: linhas por página no máximo (padrão 3)

Uso: python mock_procuracoes.py 8766
GET /api/_log mostra validações e cliques em 'Representar' (para os testes conferirem).
"""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

COOKIE_OK = "sessao=valida"
PAGINA_MAX = int(os.getenv("MOCK_PAGINA_MAX", "3"))
LIMITE_SEM_FILTRO = int(os.getenv("MOCK_LIMITE_SEM_FILTRO", "0"))      # 0 = sem limite
TODOS = ("Todos os serviços existentes e os que vierem a permitir autorização de acesso, para todos os fins "
         "de representação legal, inclusive confissão de débitos, durante o período de validade da autorização.")
PARCIAIS = ["Acessar o sistema DCTFWeb", "Processos Digitais", "Situação Fiscal do Contribuinte",
            "Cópia de Declaração"]
# Formato real do PDF: "Nome do serviço Cód.00000" (inclui serviço fora da lista-mestre)
COD = ["PGDAS-D - a partir de 01/2018 Cód.00146", "Situação Fiscal do Contribuinte Cód.00010",
       "CHAT RFB e Receita Atende - Todos os serviços disponíveis para atendimento Cód.00197"]


def _itens():
    return [
        {"nome": "ALFA COMERCIO LTDA", "doc": "11.111.111/0001-11", "validade": "31/12/2027", "situacao": "Em Análise",
         "vigencia": "08/07/2026 a 31/12/2027", "servicos": "todos"},
        {"nome": "BRUNO PESSOA", "doc": "123.456.789-09", "validade": "30/06/2027", "situacao": "Em Análise",
         "vigencia": "01/06/2026 a 30/06/2027", "servicos": "parcial"},
        {"nome": "CARVALHO INDUSTRIA LTDA", "doc": "22.222.222/0001-22", "validade": "30/11/2026", "situacao": "Ativa",
         "servicos": "todos", "rodape": "PORTO ALEGRE, 8 de Julho de 2026."},
        {"nome": "DELTA SERVICOS LTDA", "doc": "33.333.333/0001-33", "validade": "01/09/2030", "situacao": "Ativa",
         "servicos": "parcial", "rodape": "CAXIAS DO SUL, 15 de Março de 2026."},
        # Segunda Ativa da DELTA (renovação com serviço fora da lista-mestre), PDF com a lista "Cód.":
        # o aplogin junta as duas numa linha só (validade mais longa, serviços das duas)
        {"nome": "DELTA SERVICOS LTDA", "doc": "33.333.333/0001-33", "validade": "01/09/2031", "situacao": "Ativa",
         "servicos": "cod", "rodape": "CAXIAS DO SUL, 10 de Novembro de 2026."},
        {"nome": "EPSILON TRANSPORTES LTDA", "doc": "44.444.444/0001-44", "validade": "20/08/2030", "situacao": "Ativa",
         "servicos": "todos", "rodape": "CANOAS, 2 de Janeiro de 2026."},
        {"nome": "FOXTROT LTDA", "doc": "55.555.555/0001-55", "validade": "04/12/2030", "situacao": "Ativa",
         "servicos": "sem_texto"},
        {"nome": "GAMA ALIMENTOS LTDA", "doc": "66.666.666/0001-66", "validade": "02/03/2026", "situacao": "Expirada",
         "servicos": "todos", "cancelamento": "Expirada por decurso do prazo de validade em 02/03/2026",
         "rodape": "PELOTAS, 10 de Fevereiro de 2025."},
        {"nome": "HOTEL CENTRAL LTDA", "doc": "77.777.777/0001-77", "validade": "22/10/2027", "situacao": "Cancelada",
         "servicos": "parcial", "cancelamento": "Cancelada pelo outorgante em 05/05/2026",
         "rodape": "GRAMADO, 5 de Maio de 2026."},
    ] + ([   # MOCK_OCR=1: procuração escaneada (o texto só existe como imagem → precisa de OCR)
        {"nome": "IOTA ESCANEADA LTDA", "doc": "88.888.888/0001-88", "validade": "15/10/2029", "situacao": "Ativa",
         "servicos": "escaneado", "rodape": "SANTA MARIA, 3 de Abril de 2026."},
    ] if os.getenv("MOCK_OCR") == "1" else []) + [
        {"nome": f"EXTRA {i:03d} LTDA", "doc": f"90.{i:03d}.000/0001-{i % 100:02d}", "validade": "01/01/2025",
         "situacao": "Expirada", "servicos": "todos", "cancelamento": "Expirada por decurso do prazo",
         "rodape": "CURITIBA, 1 de Janeiro de 2024."}
        for i in range(int(os.getenv("MOCK_EXTRA", "0")))
    ]


ESTADO = {"itens": _itens(), "validacoes": [], "representar": 0}


def _pdf(item) -> bytes:
    import fitz
    doc = fitz.open()
    page = doc.new_page()
    if item["servicos"] == "escaneado":
        texto = (f"AUTORIZAÇÃO DE ACESSO\nOutorgante: {item['nome']} - {item['doc']}\n"
                 f"Serviços Autorizados:\n{TODOS}\n\n{item['rodape']}")
        rascunho = fitz.open()
        rascunho.new_page().insert_textbox(fitz.Rect(40, 40, 560, 800), texto, fontsize=12)
        imagem = rascunho[0].get_pixmap(dpi=200)              # vira imagem: sem camada de texto
        page.insert_image(page.rect, pixmap=imagem)
    elif item["servicos"] != "sem_texto":
        serv = (TODOS if item["servicos"] == "todos" else "\n".join(COD) if item["servicos"] == "cod"
                else "\n".join(PARCIAIS))
        texto = (f"AUTORIZAÇÃO DE ACESSO\nOutorgante: {item['nome']} - {item['doc']}\n"
                 f"Serviços Autorizados:\n{serv}\n\n{item['rodape']}\n"
                 "Documento assinado conforme Medida Provisória nº 2.200-2, de 24 de agosto de 2001.")
        page.insert_textbox(fitz.Rect(40, 40, 560, 800), texto, fontsize=9)
    else:
        page.draw_rect(fitz.Rect(40, 40, 300, 300), fill=(0.5, 0.5, 0.5))   # "escaneado": sem texto
    return doc.tobytes()


PAGINA = r"""<!doctype html><html lang="pt-br"><head><meta charset="utf-8"><title>Autorizações</title>
<style>.oculto{display:none} ng-dropdown-panel{position:absolute;top:120px;left:300px;background:#eee;border:1px solid #999}
ng-dropdown-panel div{padding:4px;cursor:pointer} .br-modal{position:fixed;top:40px;left:40px;right:40px;background:#fff;border:2px solid #333;padding:12px;z-index:9}</style>
</head><body>
<header><span>Receita Federal</span><div class="user"><span>Varejo</span><span>44.189.727/0001-34</span></div></header>
<nav>Início &gt; Minhas Autorizações de Acesso</nav><h1>Minhas Autorizações de Acesso</h1>
<br-tab-set><ul role="tablist">
  <li><button role="tab" onclick="aba('concedidas')"><span class="name">Concedidas</span></button></li>
  <li><button role="tab" onclick="aba('recebidas')"><span class="name">Recebidas</span></button></li>
</ul></br-tab-set>
<app-tabela-concedidas id="tc"><datatable-body>
  <datatable-body-row><datatable-body-cell><span>NAO PROCESSAR LTDA</span></datatable-body-cell>
  <datatable-body-cell>99.999.999/0001-99</datatable-body-cell><datatable-body-cell>01/01/2030</datatable-body-cell>
  <datatable-body-cell><button aria-label="Visualizar" class="br-button circle" onclick="fetch('/api/_concedida',{method:'POST'})"><i class="fa-file-contract"></i></button></datatable-body-cell></datatable-body-row>
</datatable-body><div class="indices">1-1 de 1 itens</div><button id="btn-next-page" disabled>&gt;</button></app-tabela-concedidas>
<app-tabela-recebidas id="tr" class="oculto">
  <button id="botao-mostrar-filtros-recebidas" aria-expanded="false" onclick="filtros()">Mostrar Filtros</button>
  <div id="painel-filtros" class="oculto">
    <ng-select id="filtro-situacao-recebidas"><div class="ng-select-container" onclick="abrir('sit')"><span class="ng-value-label" id="sitlabel">Todas</span></div></ng-select>
    <button id="botao-filtrar-recebidas" onclick="filtrar()">Filtrar</button>
  </div>
  <datatable-body id="corpo"></datatable-body>
  <div class="indices" id="ind"></div>
  <br-select><input id="pag-ex" type="hidden"><div class="ng-select-container" onclick="abrir('pag')"><span class="ng-value-label" id="paglabel">10</span></div></br-select>
  <button id="btn-next-page" aria-label="Página seguinte" onclick="ir(1)">&gt;</button>
</app-tabela-recebidas>
<div id="modal"></div>
<script>
let itens = [], situacao = 'Todas', porPagina = 10, pagina = 0, MAX = %(max)s, LIMITE = %(limite)s;
const TODOS = %(todos)s, PARCIAIS = %(parciais)s;
function aba(n) { tc.className = n === 'concedidas' ? '' : 'oculto'; tr.className = n === 'recebidas' ? '' : 'oculto'; if (n === 'recebidas') carregar(); }
function filtros() { const b = document.getElementById('botao-mostrar-filtros-recebidas');
  const ab = b.getAttribute('aria-expanded') === 'true'; b.setAttribute('aria-expanded', String(!ab));
  document.getElementById('painel-filtros').className = ab ? 'oculto' : ''; }
function abrir(qual) { fechar(); const p = document.createElement('ng-dropdown-panel');
  const ops = qual === 'sit' ? ['Todas', 'Em Análise', 'Ativa', 'Expirada', 'Cancelada'] : ['10', '20', '50', '100'];
  for (const o of ops) { const d = document.createElement('div'); d.textContent = o;
    d.onclick = () => { if (qual === 'sit') { situacao = o; sitlabel.textContent = o; } else { porPagina = +o; paglabel.textContent = o; pagina = 0; setTimeout(render, 300); } fechar(); };
    p.appendChild(d); }
  document.body.appendChild(p); }
function fechar() { document.querySelectorAll('ng-dropdown-panel').forEach(p => p.remove()); }
async function carregar() { itens = await (await fetch('/api/recebidas')).json(); render(); }
function filtrar() { pagina = 0; tr.querySelector('#corpo').innerHTML = ''; ind.textContent = 'carregando';
  setTimeout(async () => { itens = await (await fetch('/api/recebidas')).json(); render(); }, 400); }
function lista() {
  if (situacao === 'Todas') return LIMITE ? itens.slice(-LIMITE) : itens;   // sem filtro: só as últimas LIMITE
  return itens.filter(i => i.situacao === situacao); }
function render() {
  const l = lista(), tam = Math.min(porPagina, MAX), ini = pagina * tam, pag = l.slice(ini, ini + tam);
  tr.querySelector('#corpo').innerHTML = pag.map(i => `
   <datatable-row-wrapper><datatable-body-row role="row">
    <datatable-body-cell><span title="${i.nome}">${i.nome}</span></datatable-body-cell>
    <datatable-body-cell>${i.doc}</datatable-body-cell><datatable-body-cell>${i.validade}</datatable-body-cell>
    <datatable-body-cell><span class="br-tag">${i.situacao}</span></datatable-body-cell>
    <datatable-body-cell>
     ${i.situacao === 'Ativa' ? `<button class="br-button circle" aria-label="Representar" onclick="fetch('/api/_representar',{method:'POST'})"><i class="fa-user"></i></button>` : ''}
     <button class="br-button circle" aria-label="Visualizar" onclick="ver('${i.doc}', '${i.validade}')"><i class="fa-file-contract"></i></button>
     ${i.situacao === 'Em Análise' ? `<button class="br-button circle" aria-label="Validar" onclick="validar('${i.doc}')"><i class="fa-check"></i></button>` : ''}
    </datatable-body-cell></datatable-body-row></datatable-row-wrapper>`).join('');
  ind.textContent = l.length ? `${ini + 1}-${ini + pag.length} de ${l.length} itens` : '0-0 de 0 itens';
  const nx = tr.querySelector('#btn-next-page'); if (ini + tam >= l.length) nx.setAttribute('disabled', ''); else nx.removeAttribute('disabled');
}
function ir(d) { pagina += d; tr.querySelector('#corpo').innerHTML = ''; setTimeout(render, 300); }
async function ver(doc, validade) {
  const i = itens.find(x => x.doc === doc && x.validade === validade);
  if (i.situacao === 'Ativa') {           // como o portal: busca o PDF e abre numa URL blob:
    const r = await fetch('/api/pdf/' + encodeURIComponent(doc) + '?validade=' + encodeURIComponent(validade)); const b = await r.blob();
    window.open(URL.createObjectURL(b), '_blank'); return; }
  const serv = i.servicos === 'todos' ? `<p>${TODOS}</p>` : `<ol class="lista-sistemas">${PARCIAIS.map(s => `<li><span>${s}</span><small>detalhe</small></li>`).join('')}</ol>`;
  modal.innerHTML = `<div class="br-modal"><h2>Autorização de Acesso</h2><p>Outorgante: ${i.nome} - ${i.doc}</p>
   <p>Vigência ${i.vigencia || '01/01/2025 a ' + i.validade}</p><h3>Serviços</h3>${serv}
   ${i.cancelamento ? `<h3>Dados do Cancelamento</h3><p>${i.cancelamento}</p>` : ''}
   ${i.rodape ? `<p>${i.rodape}</p>` : ''}<button id="botao-fechar" onclick="modal.innerHTML=''">Fechar</button></div>`;
}
function validar(doc) {
  modal.innerHTML = `<div class="br-modal"><p>Confirma a validação da autorização de ${doc}?</p>
   <button id="botao-confirmar-acao-validar" onclick="confirmar('${doc}')">Confirmar</button></div>`; }
async function confirmar(doc) { await fetch('/api/validar/' + encodeURIComponent(doc), {method: 'POST'}); modal.innerHTML = '';
  itens = await (await fetch('/api/recebidas')).json(); render(); }
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _enviar(self, codigo, corpo, tipo="text/html; charset=utf-8", extra=None):
        dados = corpo if isinstance(corpo, bytes) else corpo.encode()
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(dados)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(dados)

    def _logado(self):
        return COOKIE_OK in (self.headers.get("Cookie") or "")

    def do_GET(self):
        caminho = urlparse(self.path).path
        if caminho.startswith("/login"):
            return self._enviar(200, "<html><body><h1>gov.br - Acesse sua conta</h1></body></html>")
        if caminho == "/api/_log":
            return self._enviar(200, json.dumps({"validacoes": ESTADO["validacoes"],
                                                 "representar": ESTADO["representar"]}), "application/json")
        if not self._logado():
            return self._enviar(302, "", extra={"Location": "/login"})
        if caminho.startswith("/servico/autorizacoes"):
            return self._enviar(200, PAGINA % {"max": PAGINA_MAX, "limite": LIMITE_SEM_FILTRO, "todos": json.dumps(TODOS),
                                               "parciais": json.dumps(PARCIAIS)})
        if caminho == "/api/recebidas":
            return self._enviar(200, json.dumps(ESTADO["itens"]), "application/json")
        if caminho.startswith("/api/pdf/"):
            doc = urllib_unquote(caminho.split("/api/pdf/")[1])
            validade = urllib_unquote((urlparse(self.path).query.split("validade=") + [""])[1])
            item = next(i for i in ESTADO["itens"] if i["doc"] == doc and (not validade or i["validade"] == validade))
            return self._enviar(200, _pdf(item), "application/pdf")
        self._enviar(404, "nao encontrado")

    def do_POST(self):
        caminho = urlparse(self.path).path
        if caminho == "/api/_reset":
            ESTADO.update({"itens": _itens(), "validacoes": [], "representar": 0})
            return self._enviar(200, "{}", "application/json")
        if not self._logado():
            return self._enviar(401, "{}", "application/json")
        if caminho.startswith("/api/validar/"):
            doc = urllib_unquote(caminho.split("/api/validar/")[1])
            for i in ESTADO["itens"]:
                if i["doc"] == doc:
                    i["situacao"] = "Ativa"
                    i.setdefault("rodape", "PORTO ALEGRE, 8 de Julho de 2026.")
            ESTADO["validacoes"].append(doc)
            return self._enviar(200, "{}", "application/json")
        if caminho == "/api/_representar":
            ESTADO["representar"] += 1
        return self._enviar(200, "{}", "application/json")


def urllib_unquote(s):
    from urllib.parse import unquote
    return unquote(s)


if __name__ == "__main__":
    porta = int(sys.argv[1]) if len(sys.argv) > 1 else 8766
    ThreadingHTTPServer(("127.0.0.1", porta), Handler).serve_forever()
