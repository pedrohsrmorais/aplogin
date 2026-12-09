"""
mock_receita.py
===============
Réplica local da página "Minhas Autorizações de Acesso" para testar a API sem
login real. Imita o que a página da Receita faz:

  - sem o cookie "sessao" válido → redireciona para /login (como o gov.br)
  - SPA: a tabela é montada por JS depois de ~1s, e só se o localStorage tiver "auth"
  - abas Concedidas / Recebidas (br-tab-set), tabela ngx-datatable
    (datatable-body-row / datatable-body-cell / span[title]) e paginação gov.br
    (botão "Página seguinte") com 3 itens por página
  - cookie "lento=N": a aba Recebidas mostra "Nenhum registro encontrado" por N segundos
    antes de montar a tabela (página da Receita lenta)
  - cookie "sso=1": a primeira visita passa pelo /login e volta sozinha depois de 2s
    (redirecionamento do gov.br que não é sessão caída)

Sessões Google (página inicial, sem login):
  - "/": página inicial do portal. Sempre abre (200), grava o cookie "visitante" se não houver e
    mostra o que recebeu: o cookie "visitante", o localStorage "preferencia" e o sessionStorage "aba"
    (para os testes conferirem que a sessão foi injetada igual à captura)
  - "/bloqueado": responde 403 (portal recusando a sessão)

Uso:  python mock_receita.py 8765
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

COOKIE_OK = "sessao=valida"

RECEBIDAS = [
    ["MULTICOLOR - INDUSTRIA E COMERCIO DE PIGMENTOS LTDA.", "89.142.103/0001-08", "30/11/2026", "Ativa"],
    ["RODRIGO FRANCISCO CECCHIN", "016.333.130-85", "01/09/2030", "Ativa"],
    ["M A DA SILVA MARTINS & CIA LTDA", "11.128.773/0001-74", "02/03/2026", "Expirada"],
    ["PRATIKA PIZZARIA LTDA", "10.320.351/0001-33", "02/09/2026", "Expirada"],
    ["VITTA CAMBORIU LARANJEIRAS SPE LTDA", "52.869.726/0001-69", "22/10/2027", "Cancelada"],
]
CONCEDIDAS = [
    ["NAO DEVE APARECER LTDA", "99.999.999/0001-99", "01/01/2030", "Ativa"],
]

PAGINA = """<!doctype html><html lang="pt-br"><head><meta charset="utf-8"><title>Serviços</title></head>
<body>
<header><span>Receita Federal</span><div class="user"><span>Audit</span><span>44.158.057/0001-99</span></div></header>
<app-root></app-root>
<script>
const RECEBIDAS = %(recebidas)s, CONCEDIDAS = %(concedidas)s, POR_PAGINA = 3, LENTO_MS = %(lento_ms)d;
let aba = 'Concedidas', pagina = 0;
function linhas(dados) {
  return dados.slice(pagina * POR_PAGINA, (pagina + 1) * POR_PAGINA).map(([n, d, v, s]) => `
    <datatable-row-wrapper><datatable-body-row role="row" class="datatable-body-row">
      <datatable-body-cell role="cell" class="datatable-body-cell"><input type="checkbox"></datatable-body-cell>
      <datatable-body-cell role="cell" class="datatable-body-cell"><div class="datatable-body-cell-label"><span title="${n}">${n.slice(0, 30)}</span></div></datatable-body-cell>
      <datatable-body-cell role="cell" class="datatable-body-cell"><div class="datatable-body-cell-label"><span title="${d}">${d}</span></div></datatable-body-cell>
      <datatable-body-cell role="cell" class="datatable-body-cell"><div class="datatable-body-cell-label"><span>${v}</span></div></datatable-body-cell>
      <datatable-body-cell role="cell" class="datatable-body-cell"><span class="br-tag">${s}</span></datatable-body-cell>
      <datatable-body-cell role="cell" class="datatable-body-cell"><button title="Visualizar">pdf</button></datatable-body-cell>
    </datatable-body-row></datatable-row-wrapper>`).join('');
}
function render() {
  const dados = aba === 'Recebidas' ? RECEBIDAS : CONCEDIDAS;
  const ultima = (pagina + 1) * POR_PAGINA >= dados.length;
  document.querySelector('app-root').innerHTML = `
    <nav>Início &gt; Minhas Autorizações de Acesso</nav>
    <h1>Minhas Autorizações de Acesso</h1>
    <div class="br-card"><br-tab-set><div class="br-tab"><nav class="tab-nav"><ul role="tablist">
      <li role="presentation" class="tab-item ${aba === 'Concedidas' ? 'active' : ''}"><button role="tab" aria-selected="${aba === 'Concedidas'}" onclick="trocar('Concedidas')">Concedidas</button></li>
      <li role="presentation" class="tab-item ${aba === 'Recebidas' ? 'active' : ''}"><button role="tab" aria-selected="${aba === 'Recebidas'}" onclick="trocar('Recebidas')">Recebidas</button></li>
    </ul></nav></div></br-tab-set>
    <ngx-datatable><datatable-header><datatable-header-cell></datatable-header-cell>
      <datatable-header-cell>De Quem</datatable-header-cell><datatable-header-cell>CPF/CNPJ</datatable-header-cell>
      <datatable-header-cell>Validade</datatable-header-cell><datatable-header-cell>Situação</datatable-header-cell>
      <datatable-header-cell>Ações</datatable-header-cell></datatable-header>
    <datatable-body>${linhas(dados)}</datatable-body></ngx-datatable>
    <nav class="br-pagination"><span>${dados.length} itens</span><div class="pagination-arrows">
      <button class="br-button circle" aria-label="Voltar página" ${pagina === 0 ? 'disabled' : ''} onclick="ir(-1)">&lt;</button>
      <button class="br-button circle" aria-label="Página seguinte" ${ultima ? 'disabled' : ''} onclick="ir(1)">&gt;</button>
    </div></nav></div>`;
}
function trocar(a) {
  aba = a; pagina = 0;
  if (a === 'Recebidas' && LENTO_MS) {
    document.querySelector('app-root').innerHTML = '<p>Nenhum registro encontrado</p>';
    return setTimeout(render, LENTO_MS);
  }
  document.querySelector('app-root').innerHTML = 'carregando...'; setTimeout(render, 700);
}
function ir(d) { pagina += d; setTimeout(render, 400); }
if (!localStorage.getItem('auth')) location.href = '/login?motivo=sem-token';
else setTimeout(render, 1000);
</script></body></html>"""


INICIAL = """<!doctype html><html lang="pt-br"><head><meta charset="utf-8"><title>Portal</title></head>
<body><h1>Serviços da Receita Federal</h1><div id="estado"></div>
<script>
document.getElementById('estado').textContent = JSON.stringify({
  visitante: %(visitante)s, preferencia: localStorage.getItem('preferencia'), aba: sessionStorage.getItem('aba')});
localStorage.setItem('visitas', String(Number(localStorage.getItem('visitas') || 0) + 1));
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _enviar(self, codigo, corpo, extra=None):
        self.send_response(codigo)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(corpo.encode())

    def do_GET(self):
        cookies = dict(c.strip().split("=", 1) for c in (self.headers.get("Cookie") or "").split(";") if "=" in c)
        if self.path == "/" or self.path.startswith("/?"):
            extra = {} if cookies.get("visitante") else {"Set-Cookie": "visitante=novo; Path=/"}
            return self._enviar(200, INICIAL % {"visitante": json.dumps(cookies.get("visitante") or "")}, extra)
        if self.path.startswith("/bloqueado"):
            return self._enviar(403, "<html><body><h1>Acesso negado</h1></body></html>")
        if self.path.startswith("/login?volta=1"):
            return self._enviar(200, "<html><body><h1>gov.br - Acesse sua conta</h1><script>"
                                     "setTimeout(() => location.href = '/servico/autorizacoes/minhas-autorizacoes', 2000)"
                                     "</script></body></html>", {"Set-Cookie": "sso_ok=1; Path=/"})
        if self.path.startswith("/login"):
            return self._enviar(200, "<html><body><h1>gov.br - Acesse sua conta</h1></body></html>")
        if self.path.startswith("/servico/autorizacoes"):
            if COOKIE_OK not in (self.headers.get("Cookie") or ""):
                return self._enviar(302, "", {"Location": "/login"})
            if cookies.get("sso") == "1" and "sso_ok" not in cookies:
                return self._enviar(302, "", {"Location": "/login?volta=1"})
            html = PAGINA % {"recebidas": json.dumps(RECEBIDAS), "concedidas": json.dumps(CONCEDIDAS),
                             "lento_ms": int(float(cookies.get("lento", 0)) * 1000)}
            return self._enviar(200, html, {"Set-Cookie": "renovado=1; Path=/"})
        self._enviar(404, "nao encontrado")


if __name__ == "__main__":
    porta = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    ThreadingHTTPServer(("127.0.0.1", porta), Handler).serve_forever()
