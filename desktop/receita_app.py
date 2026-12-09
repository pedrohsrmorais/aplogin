"""
receita_app.py
==============
App do time para as sessões da Receita Federal: o gerenciador de sessões do aplogin.

Cada certificado tem VÁRIAS sessões na API (padrão 5). As automações reservam uma sessão livre
pela API, usam e devolvem. Este app é onde o operador cria e acompanha essas sessões.

O que faz:
  - PÁGINA SESSÕES: todos os certificados, cada um com as suas sessões (1..N) e o status de cada
    uma: livre, ocupada (com qual automação), inativa ou sem login.
  - LOGAR: abre um Chrome limpo na página de autorizações; você faz o login gov.br com o
    certificado e, com a página "Minhas Autorizações" aberta, clica em "Capturar sessão"
    (só ativo durante um login). O app envia cookies + storage para a API, que testa a sessão.
    "Logar pendentes" faz isso em sequência: sessão 1 do certificado 1, sessão 2 do certificado 1...
    depois todas as do certificado 2, e assim por diante (só as inativas ou sem login).
  - VERIFICAR: pede para a API abrir a página com a sessão agora e conferir se está ativa.
  - USAR SESSÃO: reserva a sessão na API (fica "ocupada" por você) e abre um Chrome já logado.
    Quando você fecha esse Chrome, o app devolve a sessão.
  - PÁGINA RESERVAS: as sessões em uso pelas automações e quem está esperando na fila.
    "Liberar" tira a reserva de uma automação travada.
  - PÁGINA SESSÕES GOOGLE: sessões do navegador Google Chrome, sem certificado e sem login (lista livre,
    até 30). "Criar sessão" abre um Chrome limpo na página do campo (padrão: página inicial do portal
    da Receita); com a página aberta, "Capturar sessão" envia cookies + storage + user agent para a API.
    As automações reservam essas sessões em /api/google/reservas, como as de certificado.
    (A página "Sessões" das sessões por certificado agora se chama "Sessões Certificado".)
  - PÁGINA LOGIN AUTOMÁTICO: um robô que fica rodando e loga sozinho as sessões de certificado pendentes,
    partindo de uma sessão Google: abre o portal, clica em "Entrar com gov.br", depois em "Seu certificado
    digital", e o Chrome escolhe o certificado pela política AutoSelectCertificateForUrls (login_automatico.py).

Entrada: login central do grupo (apusers), com e-mail e senha. O app manda para a API do aplogin, que
fala com o apusers; o app NÃO carrega chave nenhuma (nem API_SECRET, nem a chave do apusers). Recebe só
o token pessoal da pessoa, que vence em minutos e é renovado sozinho enquanto o app está aberto.
O que cada um pode fazer vem do papel no apusers (visualizador, operador, gestor).
Tempo de tela, ocioso e "o que está fazendo" vão para a API (POST /api/atividade).

Configuração (formato .env), da menor para a maior prioridade:
    1. padrão:  API_URL=http://192.168.1.100:3068
    2. embutida no .exe: o desktop/.env usado no build (build_exe.bat)
    3. arquivo .env na mesma pasta do .exe (ou do .py)
    4. variável de ambiente API_URL

Rodar:   python receita_app.py          (pip install -r requirements.txt)
Gerar:   build_exe.bat                  (Windows → entrega\\receita_app.exe)
"""

import json
import os
import platform
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from tkinter import TclError, messagebox, ttk
from urllib.parse import urlparse

import customtkinter as ctk
import requests

from chrome_local import CdpSessao, ChromeLocal, avaliar, capturar_pagina, injetar_sessao
from login_automatico import LoginAutomatico, PoliticaCertificado, certificados_windows, \
    escolher_certificado

# ── Configuração ──────────────────────────────────────────────────────────────

CONGELADO = getattr(sys, "frozen", False)                       # rodando como .exe (PyInstaller)
BASE_DIR  = Path(sys.executable).parent if CONGELADO else Path(__file__).resolve().parent
ENV_LOCAL = BASE_DIR / ".env"
ENV_EMBUTIDO = Path(getattr(sys, "_MEIPASS", BASE_DIR)) / "config_embutida.env"
API_URL_PADRAO = "http://192.168.1.100:3068"


def ler_env(arquivo: Path) -> dict:
    """KEY=VALUE por linha; ignora vazias e comentários; aceita valor entre aspas."""
    valores = {}
    try:
        linhas = arquivo.read_text(encoding="utf-8-sig").splitlines()
    except (FileNotFoundError, OSError):
        return valores
    for linha in linhas:
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        chave, valor = linha.split("=", 1)
        valores[chave.strip()] = valor.strip().strip('"').strip("'")
    return valores


# API_SECRET e SECRET_LOGIN da versão anterior são IGNORADOS: o app não carrega mais chave nenhuma.
CHAVES_CONFIG = ("API_URL", "ULTIMO_EMAIL")


def _carregar_config() -> dict:
    cfg = {"API_URL": API_URL_PADRAO, "ULTIMO_EMAIL": ""}
    ambiente = {k: os.environ[k] for k in CHAVES_CONFIG if os.environ.get(k)}
    for fonte in (ler_env(ENV_EMBUTIDO), ler_env(ENV_LOCAL), ambiente):
        cfg.update({k.upper(): v for k, v in fonte.items() if k.upper() in cfg and v})   # api_url = API_URL
    url = cfg["API_URL"].rstrip("/")
    if "://" not in url:
        url = "http://" + url          # aceita "192.168.1.100:3068"
    return {"api_url": url, "ultimo_email": cfg["ULTIMO_EMAIL"]}


def salvar_env_local(chave: str, valor: str):
    """Grava/atualiza uma chave no .env ao lado do app (mantém as outras linhas)."""
    linhas = ENV_LOCAL.read_text(encoding="utf-8").splitlines() if ENV_LOCAL.exists() else []
    linhas = [l for l in linhas if not l.strip().startswith(f"{chave}=")] + [f"{chave}={valor}"]
    ENV_LOCAL.write_text("\n".join(linhas) + "\n", encoding="utf-8")


CONFIG = _carregar_config()

URL_AUTORIZACOES = "https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes"
HOST_RECEITA     = "servicos.receitafederal.gov.br"
DOMINIO_COOKIES  = "gov.br"        # só cookies de *.gov.br vão para a API
PORTA_CDP        = 9333            # Chrome do login (porta própria: não briga com outro Chrome de debug)
PORTA_GOOGLE     = 9350            # Chrome das "Sessões Google" (não briga com o do login nem com o do "Usar")
PORTA_USAR_BASE  = 9400            # Chrome do "Usar sessão": 9400 + certificado × 50 + sessão
PERFIS_DIR       = BASE_DIR / "_chrome_receita"
URL_GOOGLE_PADRAO = "https://servicos.receitafederal.gov.br/"   # onde a sessão Google é criada (dá para trocar na tela)
ABA_SESSOES, ABA_RESERVAS, ABA_GOOGLE = "Sessões Certificado", "Reservas", "Sessões Google"
ABA_AUTO         = "Login automático"
PAGINAS          = [ABA_SESSOES, ABA_GOOGLE, ABA_AUTO, ABA_RESERVAS]
PASTA_AUTO       = BASE_DIR / "_login_automatico"      # backup da política do Chrome + prints de erro
LOG_AUTO_LINHAS  = 600                                 # linhas do log do login automático na tela
INTERVALO_MS     = 5000            # atualização automática da página aberta
RENOVAR_USO_S    = 10 * 60         # o "Usar sessão" renova a própria reserva a cada 10 min
DURACAO_USO_S    = 30 * 60
ESPERA_LOGIN_S   = 30 * 60         # tempo máximo de um login aberto sem captura
RE_CNPJ          = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")
RECURSOS_NECESSARIOS = {"multi_sessoes", "reservas", "login_central", "sessoes_google"}
OCIOSO_S         = 5 * 60          # sem mexer no app por isso = "ocioso" (o tempo de tela para de contar)
CORTE_TELA_S     = 5 * 60          # tela aberta há mais que isso: manda o pedaço (perde pouco se o app cair)
ATIVIDADE_MS     = 60 * 1000       # presença + tempo de tela vão para a API a cada minuto
MODULO           = "Gerenciador de sessões"

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_OCUPADA = "#1a6aad"
COR_AVISO   = "#d68910"
COR_NEUTRA  = "gray50"
COR_LOGAR   = "#1a6aad"
COR_DESATIVADO = ("gray70", "gray30")
COR_PADRAO  = ("#3a7ebf", "#1f538d")       # azul padrão dos botões do customtkinter

ROTULO_STATUS = {"active": ("Livre", COR_ATIVA), "busy": ("Ocupada", COR_OCUPADA),
                 "inactive": ("Inativa", COR_INATIVA), "sem_login": ("Sem login", COR_NEUTRA),
                 "verificando": ("Verificando…", COR_AVISO)}


def so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ── API ───────────────────────────────────────────────────────────────────────

class ErroApi(RuntimeError):
    def __init__(self, mensagem: str, codigo: str | None = None, status: int | None = None, corpo: dict | None = None):
        super().__init__(mensagem)
        self.codigo, self.status, self.corpo = codigo, status, corpo or {}


class SessaoExpirada(ErroApi):
    """O login venceu e não deu para renovar (ou o acesso foi tirado no apusers): é preciso entrar de novo."""


# Respostas que significam "a pessoa não pode mais usar o app agora" (o app volta para a entrada).
CODIGOS_SAIR = {"acesso_restrito", "usuario_inativo", "usuario_pendente", "servico_desativado"}


class Api:
    """Fala só com a API do aplogin. Guarda o token da pessoa na memória (nunca em disco) e renova
    sozinho quando ele vence. A renovação é de uso único: uma trava garante que só uma thread renova."""

    def __init__(self, url: str):
        self.url = url
        self.cliente = f"app, {platform.node()}"       # a API põe o nome da pessoa na frente
        self.usuario = None                           # {id, email, nome, papel, permissoes}
        self._access = self._refresh = None
        self._trava = threading.Lock()

    @property
    def logado(self) -> bool:
        return self._access is not None

    def pode(self, acao: str) -> bool:
        return bool(self.usuario and acao in self.usuario.get("permissoes", []))

    def _http(self, metodo: str, caminho: str, timeout: float, token: str | None = None, **kw) -> requests.Response:
        try:
            return requests.request(metodo, f"{self.url}/api{caminho}", timeout=timeout,
                                    headers={"Authorization": f"Bearer {token}"} if token else {}, **kw)
        except requests.ConnectionError:
            raise ErroApi(f"sem conexão com a API em {self.url} — ela está no ar? "
                          f"O endereço/porta (API_URL) está certo?") from None
        except requests.Timeout:
            raise ErroApi(f"a API em {self.url} demorou mais de {int(timeout)}s para responder") from None

    @staticmethod
    def _corpo(r: requests.Response) -> dict:
        try:
            return r.json()
        except ValueError:
            r.raise_for_status()
            raise ErroApi(f"Resposta inesperada da API ({r.status_code})", status=r.status_code)

    @staticmethod
    def _erro(r: requests.Response, corpo: dict, classe=ErroApi) -> ErroApi:
        erro = corpo.get("error") or corpo.get("detail") or f"HTTP {r.status_code}"
        if isinstance(erro, list):   # validação do FastAPI
            erro = "; ".join(f"{'.'.join(map(str, e.get('loc', [])))}: {e.get('msg')}" for e in erro)
        return classe(str(erro), corpo.get("codigo"), r.status_code, corpo)

    def _req(self, metodo: str, caminho: str, timeout: float = 30, **kw) -> dict:
        token = self._access
        if not token:
            raise SessaoExpirada("Entre com o seu usuário para usar o app.", "nao_autenticado")
        r = self._http(metodo, caminho, timeout, token, **kw)
        corpo = self._corpo(r)
        if r.status_code == 401 and corpo.get("codigo") == "token_expirado":
            self._renovar(token)
            r = self._http(metodo, caminho, timeout, self._access, **kw)
            corpo = self._corpo(r)
        if r.status_code == 401 or (r.status_code == 403 and corpo.get("codigo") in CODIGOS_SAIR):
            self._access = self._refresh = None
            raise self._erro(r, corpo, SessaoExpirada)
        if r.status_code >= 400:
            raise self._erro(r, corpo)
        return corpo

    def _renovar(self, token_vencido: str):
        with self._trava:
            if self._access and self._access != token_vencido:
                return                                # outra thread já renovou
            if not self._refresh:
                raise SessaoExpirada("Sua sessão expirou: entre de novo.", "sessao_expirada")
            r = self._http("POST", "/auth/refresh", 15, json={"refresh_token": self._refresh})
            corpo = self._corpo(r)
            if r.status_code >= 400:
                self._access = self._refresh = None
                raise self._erro(r, corpo, SessaoExpirada)
            self._access, self._refresh = corpo["access_token"], corpo["refresh_token"]

    # ── Login central ──
    def entrar(self, email: str, senha: str) -> dict:
        r = self._http("POST", "/auth/login", 25, json={"email": email, "senha": senha})
        corpo = self._corpo(r)
        if r.status_code >= 400:
            raise self._erro(r, corpo)
        self._access, self._refresh, self.usuario = corpo["access_token"], corpo["refresh_token"], corpo["usuario"]
        return self.usuario

    def cadastrar(self, dados: dict) -> dict:
        r = self._http("POST", "/auth/cadastro", 25, json=dados)
        corpo = self._corpo(r)
        if r.status_code >= 400:
            raise self._erro(r, corpo)
        return corpo

    def sair(self):
        token, self._access, self._refresh, self.usuario = self._access, None, None, None
        if token:
            try:
                self._http("POST", "/auth/logout", 5, token)
            except Exception:
                pass

    def atividade(self, eventos: list[dict], presenca: dict | None = None, timeout: float = 10) -> dict:
        return self._req("POST", "/atividade", timeout=timeout, json={"events": eventos, "presence": presenca})

    # ── Sessões e reservas ──
    def health(self) -> dict:
        r = self._http("GET", "/health", 8)
        return self._corpo(r)

    def sessions(self) -> dict:
        return self._req("GET", "/sessions", timeout=15)

    def verificar(self, cert_id: int, n: int) -> dict:
        return self._req("POST", f"/sessions/{cert_id}/{n}/status", timeout=180)

    def verificar_certificado(self, cert_id: int) -> dict:
        return self._req("POST", f"/sessions/{cert_id}/status", timeout=600)

    def verificar_todas(self) -> dict:
        return self._req("POST", "/sessions/status", timeout=1800)

    def enviar_login(self, cert_id: int, n: int, dados: dict) -> dict:
        return self._req("POST", f"/sessions/{cert_id}/{n}/cookies", json=dados, timeout=180)

    def liberar(self, cert_id: int, n: int) -> dict:
        return self._req("POST", f"/sessions/{cert_id}/{n}/liberar", timeout=15)

    def reservas(self) -> dict:
        return self._req("GET", "/reservas", timeout=15)

    def reservar(self, cert_id: int, n: int, duracao_s: int) -> dict:
        return self._req("POST", "/reservas", timeout=30, json={
            "certificado": str(cert_id), "sessao": n, "cliente": self.cliente, "duracao_s": duracao_s})

    def renovar(self, token: str, duracao_s: int) -> dict:
        return self._req("POST", f"/reservas/{token}/renovar", json={"duracao_s": duracao_s}, timeout=15)

    def concluir(self, token: str) -> dict:
        return self._req("POST", f"/reservas/{token}/concluir", json={}, timeout=15)

    # ── Sessões Google (sem certificado: lista livre) ──
    def google_sessoes(self) -> dict:
        return self._req("GET", "/google/sessoes", timeout=15)

    def google_criar(self, dados: dict) -> dict:
        return self._req("POST", "/google/sessoes", json=dados, timeout=180)

    def google_recriar(self, n: int, dados: dict) -> dict:
        return self._req("POST", f"/google/sessoes/{n}/cookies", json=dados, timeout=180)

    def google_verificar(self, n: int) -> dict:
        return self._req("POST", f"/google/sessoes/{n}/status", timeout=180)

    def google_verificar_todas(self) -> dict:
        return self._req("POST", "/google/sessoes/status", timeout=1800)

    def google_liberar(self, n: int) -> dict:
        return self._req("POST", f"/google/sessoes/{n}/liberar", timeout=15)

    def google_apagar(self, n: int) -> dict:
        return self._req("DELETE", f"/google/sessoes/{n}", timeout=15)

    def google_reservar(self, cliente: str, duracao_s: int, esperar_s: int = 0) -> dict:
        """Reserva uma sessão Google livre (o login automático parte dela)."""
        return self._req("POST", "/google/reservas", timeout=esperar_s + 30, json={
            "cliente": f"{cliente} ({self.cliente})", "duracao_s": duracao_s, "esperar_s": esperar_s})

    def google_concluir(self, token: str, dados: dict | None = None) -> dict:
        return self._req("POST", f"/google/reservas/{token}/concluir", json=dados or {}, timeout=15)


api = Api(CONFIG["api_url"])


# ── Chrome local ──────────────────────────────────────────────────────────────
#   ChromeLogin       porta 9333                  o operador faz o login e clica em "Capturar sessão"
#   ChromeGoogle      porta 9350                  "Sessões Google": Chrome limpo, captura sem login
#   ChromeAutomatico  porta 9370                  "Login automático" (login_automatico.py)
#   ChromeSessao      porta 9400 + cert×50 + n    "Usar sessão": abre a página já logada com a sessão
# O Chrome/CDP em si (abrir, abas, injetar, capturar) fica em chrome_local.py.


def aba_receita(chrome: ChromeLocal) -> dict | None:
    for aba in chrome.abas() or []:
        if urlparse(aba.get("url", "")).hostname == HOST_RECEITA:
            return aba
    return None


def cnpj_logado(texto: str) -> str | None:
    """CNPJ do cabeçalho da página de autorizações (o último antes de 'Minhas Autorizações')."""
    corte = texto.find("Minhas Autoriza")
    cnpjs = RE_CNPJ.findall(texto[:corte] if corte > 0 else "")
    return so_digitos(cnpjs[-1]) if cnpjs else None


def capturar_login(chrome: ChromeLocal) -> dict:
    """Cookies do gov.br + storage da página + user agent + CNPJ logado (o que a API recebe no login)."""
    aba = aba_receita(chrome)
    if not aba:
        raise RuntimeError(f"nenhuma aba do {HOST_RECEITA} aberta. Termine o login e abra a página "
                           f"'Minhas Autorizações de Acesso' antes de capturar.")
    dados = capturar_pagina(aba["webSocketDebuggerUrl"], DOMINIO_COOKIES)
    if not dados["cookies"]:
        raise RuntimeError("nenhum cookie do gov.br no navegador — o login foi concluído?")
    dados["titular_cnpj"] = cnpj_logado(dados.pop("texto"))
    dados["verificar"] = True
    return dados


class ChromeLogin(ChromeLocal):
    """Chrome do login: o operador loga e clica em "Capturar sessão". Perfil limpo a cada login:
    cada sessão é um login independente."""

    def __init__(self, cert_id: int, n: int):
        super().__init__(PORTA_CDP, PERFIS_DIR / f"login_{cert_id}_{n}", URL_AUTORIZACOES)

    def aba_receita(self) -> dict | None:
        return aba_receita(self)

    def na_pagina_autorizacoes(self) -> bool:
        aba = self.aba_receita()
        if not aba or "/servico/autorizacoes" not in aba.get("url", ""):
            return False
        try:
            texto = avaliar(aba["webSocketDebuggerUrl"], "document.body ? document.body.innerText : ''") or ""
        except Exception:
            return False
        return "Minhas Autoriza" in texto

    def capturar(self) -> dict:
        return capturar_login(self)


class ChromeGoogle(ChromeLocal):
    """Chrome das "Sessões Google": perfil limpo a cada criação, aberto na página pedida (padrão: página
    inicial do portal da Receita). Sem login: a "sessão" é o que o navegador guardou ao abrir a página
    (todos os cookies dele, o storage da página e o user agent)."""

    def __init__(self, url: str):
        super().__init__(PORTA_GOOGLE, PERFIS_DIR / "google", url)
        self.host = urlparse(url).hostname

    def aba_alvo(self) -> dict | None:
        """A aba no site pedido; sem ela, a primeira aba com página carregada."""
        abas = self.abas() or []
        for aba in abas:
            if urlparse(aba.get("url", "")).hostname == self.host:
                return aba
        return next((a for a in abas if str(a.get("url", "")).startswith("http")), None)

    def capturar(self) -> dict:
        """Todos os cookies do navegador + storage da página + user agent (mesmo formato do login das
        sessões de certificado, para a API e os robôs tratarem igual)."""
        aba = self.aba_alvo()
        if not aba:
            raise RuntimeError("nenhuma página aberta no Chrome. Abra a página e tente de novo.")
        dados = capturar_pagina(aba["webSocketDebuggerUrl"])
        dados.pop("texto", None)
        if not dados["cookies"]:
            raise RuntimeError("o navegador ainda não tem nenhum cookie — espere a página carregar e capture de novo.")
        dados["maquina"] = platform.node()
        dados["verificar"] = True
        return dados


class ChromeSessao(ChromeLocal):
    """ "Usar sessão": Chrome separado (um por sessão) já logado com a sessão reservada na API."""

    def __init__(self, cert_id: int, n: int, user_agent: str | None):
        super().__init__(PORTA_USAR_BASE + cert_id * 50 + n, PERFIS_DIR / f"usar_{cert_id}_{n}", "about:blank",
                         user_agent=user_agent)
        self.aviso = None

    def abrir_com(self, cred: dict) -> str:
        """Coloca cookies e storage no Chrome e abre a página de autorizações. Retorna a URL final."""
        self.abrir()
        aba = (self.abas() or [None])[0]
        if not aba:
            raise RuntimeError("o Chrome abriu sem nenhuma aba")
        s = CdpSessao(aba["webSocketDebuggerUrl"], timeout=30)
        try:
            recusados = injetar_sessao(s, cred)
            s.chamar("Page.navigate", {"url": cred.get("url_verificacao") or URL_AUTORIZACOES})
            # Mantém a conexão até a página montar (o script de storage vale enquanto ela existir)
            url = ""
            for _ in range(30):
                time.sleep(1)
                estado = s.avaliar("JSON.stringify({u: location.href, t: document.body ? document.body.innerText : ''})")
                if not estado:
                    continue
                estado = json.loads(estado)
                url = estado["u"]
                if "Minhas Autoriza" in estado["t"] or "acesso.gov.br" in url or "login" in url.lower():
                    break
            if recusados:
                self.aviso = f"{recusados} cookie(s) recusado(s) pelo Chrome"
            return url
        finally:
            s.fechar()


# ── Formatação ────────────────────────────────────────────────────────────────

def formatar_data(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return "—"
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%d/%m %H:%M")


def formatar_hora(iso: str | None) -> str:
    texto = formatar_data(iso)
    return texto.split(" ")[-1] if texto != "—" else "—"


def duracao_desde(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    s = max(0, int((datetime.now(tz=timezone.utc) - dt).total_seconds()))
    return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"


def texto_contagem(k: dict) -> str:
    partes = [f"{k['livres']} livre(s)", f"{k['ocupadas']} ocupada(s)"]
    if k.get("verificando"):
        partes.append(f"{k['verificando']} verificando")
    if k.get("inativas"):
        partes.append(f"{k['inativas']} inativa(s)")
    if k.get("sem_login"):
        partes.append(f"{k['sem_login']} sem login")
    if k.get("esperando"):
        partes.append(f"{k['esperando']} esperando")
    return " · ".join(partes)


def status_exibido(s: dict) -> str:
    return "verificando" if s.get("verificando") and s["status"] == "active" else s["status"]


def pendente(s: dict) -> bool:
    """Sessão que precisa de login: inativa ou sem login (as livres e ocupadas ficam)."""
    return s["status"] in ("inactive", "sem_login")


def saudacao(nome: str) -> str:
    h = datetime.now().hour
    return f"{'Bom dia' if h < 12 else 'Boa tarde' if h < 18 else 'Boa noite'}, {nome}!"


def centralizar(janela, pai, largura: int, altura: int):
    """Abre o diálogo no meio da janela do app."""
    pai.update_idletasks()
    x = pai.winfo_rootx() + max(0, (pai.winfo_width() - largura) // 2)
    y = pai.winfo_rooty() + max(0, (pai.winfo_height() - altura) // 3)
    janela.geometry(f"{largura}x{altura}+{x}+{y}")


def habilitar(botao, pode: bool, cor=COR_PADRAO):
    """Botão que depende do papel da pessoa no apusers: desabilitado (cinza) quando ela não pode."""
    botao.configure(state="normal" if pode else "disabled", fg_color=cor if pode else COR_DESATIVADO)


# ── Diálogos ──────────────────────────────────────────────────────────────────

class DialogEntrar(ctk.CTkToplevel):
    """Entrada do app: e-mail + senha do login central (apusers). Pedido toda vez que o app abre."""

    def __init__(self, pai, email_inicial: str = "", aviso: str = ""):
        super().__init__(pai)
        self.title("Entrar")
        centralizar(self, pai, 400, 340)
        self.resizable(False, False)
        self.transient(pai)
        self.resultado = None
        self._pai = pai
        ctk.CTkLabel(self, text="Sessões da Receita Federal", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(18, 2))
        ctk.CTkLabel(self, text="Entre com o seu usuário do login central do grupo.", text_color="gray60").pack()
        self._email = ctk.CTkEntry(self, width=300, placeholder_text="E-mail")
        self._email.pack(pady=(16, 6))
        if email_inicial:
            self._email.insert(0, email_inicial)
        self._senha = ctk.CTkEntry(self, width=300, placeholder_text="Senha", show="•")
        self._senha.pack(pady=6)
        self._erro = ctk.CTkLabel(self, text=aviso, text_color=COR_INATIVA, wraplength=340, justify="center")
        self._erro.pack(pady=(2, 0))
        self._botao = ctk.CTkButton(self, text="Entrar", width=300, command=self._entrar)
        self._botao.pack(pady=(6, 4))
        ctk.CTkButton(self, text="Não tem conta? Criar conta", width=300, fg_color="transparent",
                      text_color=(COR_LOGAR, "#7fb2e5"), hover_color=("gray85", "gray20"),
                      command=self._criar_conta).pack(pady=(0, 10))
        for campo in (self._email, self._senha):
            campo.bind("<Return>", lambda _e: self._entrar())
        self.after(100, lambda: (self.grab_set(), (self._senha if email_inicial else self._email).focus_set()))

    def _entrar(self):
        email, senha = self._email.get().strip().lower(), self._senha.get()
        if not email or not senha:
            self._erro.configure(text="Digite o e-mail e a senha.")
            return
        self._botao.configure(state="disabled", text="Entrando...")
        self._erro.configure(text="")

        def trabalho():
            try:
                resultado = api.entrar(email, senha), None
            except Exception as e:
                resultado = None, e
            self.after(0, lambda: self._fim(*resultado))
        threading.Thread(target=trabalho, daemon=True).start()

    def _fim(self, usuario, erro):
        if not self.winfo_exists():
            return
        self._botao.configure(state="normal", text="Entrar")
        if erro:
            self._senha.delete(0, "end")
            self._erro.configure(text=str(erro))
            return
        self.resultado = usuario
        self.grab_release()
        self.destroy()

    def _criar_conta(self):
        self.grab_release()
        dialogo = DialogCadastro(self, self._email.get().strip())
        self.wait_window(dialogo)
        if self.winfo_exists():
            self.grab_set()
            if dialogo.enviado:
                self._erro.configure(text="Cadastro enviado. Você entra quando o administrador aprovar.",
                                     text_color=COR_ATIVA)


class DialogCadastro(ctk.CTkToplevel):
    """Criar conta pelo app: fica pendente no apusers e, aprovada, já vem com acesso ao aplogin."""

    def __init__(self, pai, email: str = ""):
        super().__init__(pai)
        self.title("Criar conta")
        centralizar(self, pai, 420, 470)
        self.resizable(False, False)
        self.transient(pai)
        self.enviado = False
        ctk.CTkLabel(self, text="Criar conta", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(16, 2))
        ctk.CTkLabel(self, text="O administrador aprova antes do primeiro acesso.", text_color="gray60").pack()
        self._campos = {}
        for chave, rotulo, oculto in (("nome", "Nome completo", False), ("email", "E-mail", False),
                                      ("area", "Área / setor (opcional)", False), ("cargo", "Cargo (opcional)", False),
                                      ("senha", "Senha (mínimo 8)", True), ("confirmar", "Repita a senha", True),
                                      ("justificativa", "Para que você precisa de acesso? (opcional)", False)):
            campo = ctk.CTkEntry(self, width=330, placeholder_text=rotulo, show="•" if oculto else "")
            campo.pack(pady=4)
            self._campos[chave] = campo
        if email:
            self._campos["email"].insert(0, email)
        self._erro = ctk.CTkLabel(self, text="", text_color=COR_INATIVA, wraplength=360)
        self._erro.pack()
        self._botao = ctk.CTkButton(self, text="Enviar cadastro", width=330, command=self._enviar)
        self._botao.pack(pady=(4, 12))
        self.after(100, lambda: (self.grab_set(), self._campos["nome"].focus_set()))

    def _enviar(self):
        d = {k: c.get().strip() for k, c in self._campos.items()}
        if d["senha"] != d["confirmar"]:
            return self._erro.configure(text="As senhas não conferem.")
        if len(d["senha"]) < 8 or len(d["nome"]) < 2 or "@" not in d["email"]:
            return self._erro.configure(text="Preencha nome, e-mail e uma senha de pelo menos 8 caracteres.")
        corpo = {"nome": d["nome"], "email": d["email"].lower(), "senha": d["senha"], "area": d["area"] or None,
                 "cargo": d["cargo"] or None, "justificativa": d["justificativa"] or None}
        self._botao.configure(state="disabled", text="Enviando...")

        def trabalho():
            try:
                resultado = api.cadastrar(corpo), None
            except Exception as e:
                resultado = None, e
            self.after(0, lambda: self._fim(*resultado))
        threading.Thread(target=trabalho, daemon=True).start()

    def _fim(self, _res, erro):
        if not self.winfo_exists():
            return
        if erro:
            self._botao.configure(state="normal", text="Enviar cadastro")
            return self._erro.configure(text=str(erro))
        self.enviado = True
        self.grab_release()
        self.destroy()


# ── Atividade: tempo de tela, ocioso e presença ───────────────────────────────

class Atividade:
    """Tempo de tela por usuário (cada página do app é uma "tela" do módulo), ocioso e "o que está fazendo".
    O app decide os nomes e manda no formato do apusers para a API do aplogin, que repassa.
    As AÇÕES (verificar, logar, usar...) a própria API registra; aqui é só o que só o app sabe."""

    def __init__(self, app):
        self.app = app
        self.tela = None
        self.inicio = None
        self.fila: list[dict] = []
        self.ultimo_input = time.time()
        self.ocioso = False
        self.fazendo = None
        self._trava = threading.Lock()

    def houve_input(self, _evento=None):
        self.ultimo_input = time.time()
        if self.ocioso and api.logado:
            self.ocioso = False
            self.abrir(self.app._aba)
            self.enviar("ativo")

    def abrir(self, tela: str):
        self.fechar()
        if not api.logado or self.ocioso:
            return
        self.tela, self.inicio = tela, datetime.now(timezone.utc)

    def fechar(self, fim: datetime | None = None):
        if not self.inicio:
            return
        fim = fim or datetime.now(timezone.utc)
        ms = int((fim - self.inicio).total_seconds() * 1000)
        if ms >= 1000:
            with self._trava:
                self.fila.append({"type": "tela", "name": self.tela, "started_at": self.inicio.isoformat(),
                                  "ended_at": fim.isoformat(), "duration_ms": ms,
                                  "metadata": {"modulo": MODULO, "app": "desktop", "maquina": platform.node()}})
        self.inicio = None

    def definir(self, fazendo: str | None):
        """O que a pessoa está fazendo agora (vai na presença): 'Logando 8. Audit · sessão 3'..."""
        self.fazendo = fazendo
        self.enviar("ativo")

    def tick(self):
        """A cada minuto: marca ocioso, corta telas longas e manda presença + tempo de tela."""
        try:
            if api.logado:
                agora = time.time()
                if not self.ocioso and agora - self.ultimo_input > OCIOSO_S:
                    self.fechar(datetime.fromtimestamp(self.ultimo_input, timezone.utc))
                    self.ocioso = True
                elif self.inicio and (datetime.now(timezone.utc) - self.inicio).total_seconds() > CORTE_TELA_S:
                    self.fechar()
                    self.abrir(self.app._aba)
                self.enviar("ocioso" if self.ocioso else "ativo")
        finally:
            self.app.after(ATIVIDADE_MS, self.tick)

    def enviar(self, status: str | None = None, sincrono: bool = False):
        if not api.logado:
            return
        with self._trava:
            eventos, self.fila = self.fila[:500], self.fila[500:]
        presenca = {"screen": self.tela or self.app._aba, "activity": self.fazendo, "status": status} if status else None
        if not eventos and not presenca:
            return

        def mandar():
            try:
                api.atividade(eventos, presenca, timeout=5 if sincrono else 10)
            except SessaoExpirada:
                pass
            except Exception:
                with self._trava:                     # API fora: guarda para a próxima (sem crescer sem limite)
                    self.fila[:0] = eventos
                    del self.fila[2000:]
        if sincrono:
            mandar()
        else:
            threading.Thread(target=mandar, daemon=True).start()


# ── Cartão de uma sessão ──────────────────────────────────────────────────────

class CartaoSessao(ctk.CTkFrame):
    """Uma sessão de um certificado: status, detalhes e os botões Logar / Verificar / Usar."""

    def __init__(self, pai, app, cert: dict, n: int):
        super().__init__(pai, border_width=1, border_color=("gray75", "gray30"), corner_radius=8)
        self.app, self.cert, self.n = app, cert, n
        self.dados = None
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=8, pady=(6, 0))
        ctk.CTkLabel(topo, text=f"Sessão {n}", font=ctk.CTkFont(weight="bold")).pack(side="left")
        self._status = ctk.CTkLabel(topo, text="—", font=ctk.CTkFont(weight="bold"))
        self._status.pack(side="right")
        self._info = ctk.CTkLabel(self, text="", justify="left", anchor="w", text_color="gray55",
                                  font=ctk.CTkFont(size=11), wraplength=180)
        self._info.pack(fill="x", padx=8)
        botoes = ctk.CTkFrame(self, fg_color="transparent")
        botoes.pack(fill="x", padx=6, pady=(2, 7))
        fonte = ctk.CTkFont(size=11)
        self._b_logar = ctk.CTkButton(botoes, text="Logar", width=56, height=24, font=fonte, fg_color=COR_LOGAR,
                                      command=lambda: app.logar(cert, n))
        self._b_logar.pack(side="left", padx=2)
        self._b_verificar = ctk.CTkButton(botoes, text="Verificar", width=62, height=24, font=fonte,
                                          command=lambda: app.verificar(cert, n))
        self._b_verificar.pack(side="left", padx=2)
        self._b_usar = ctk.CTkButton(botoes, text="Usar", width=56, height=24, font=fonte,
                                     command=self._acao_usar)
        self._b_usar.pack(side="left", padx=2)

    def _acao_usar(self):
        s = self.dados or {}
        if self.app.minha_reserva(self.cert["id"], self.n):
            self.app.devolver(self.cert["id"], self.n)
        elif s.get("status") == "busy":
            self.app.liberar(self.cert, self.n, (s.get("reserva") or {}).get("cliente"))
        else:
            self.app.usar_sessao(self.cert, self.n)

    def atualizar(self, s: dict):
        self.dados = s
        st = status_exibido(s)
        rotulo, cor = ROTULO_STATUS.get(st, (st, COR_NEUTRA))
        minha = self.app.minha_reserva(self.cert["id"], self.n)
        if st == "busy" and minha:
            rotulo = "Com você"
        self._status.configure(text=rotulo, text_color=cor)
        self.configure(border_color=cor if st in ("active", "busy", "inactive") else ("gray75", "gray30"))
        if st == "busy":
            r = s.get("reserva") or {}
            info = f"por {r.get('cliente')}\ndesde {formatar_hora(r.get('inicio'))} · vence {formatar_hora(r.get('expira_em'))}"
        elif st == "sem_login":
            info = "nenhum login ainda\n"
        else:
            info = (f"login {formatar_data(s.get('logged_in_at'))}\n"
                    f"verificada {formatar_data(s.get('last_check_at'))}")
            if st == "inactive" and s.get("motivo"):
                info += f"\n{s['motivo'][:70]}"
        self._info.configure(text=info, text_color=COR_INATIVA if st == "inactive" else "gray55")

        # Botões: o estado da sessão E o papel da pessoa no apusers (api.pode)
        ocupada = st == "busy"
        pode_logar = not ocupada and api.pode("logar")
        self._b_logar.configure(state="normal" if pode_logar else "disabled",
                                fg_color=(COR_LOGAR if pendente(s) else "gray40") if pode_logar else COR_DESATIVADO)
        pode_verificar = st in ("active", "inactive") and api.pode("verificar")
        self._b_verificar.configure(state="normal" if pode_verificar else "disabled",
                                    fg_color=COR_PADRAO if pode_verificar else COR_DESATIVADO)
        if minha:
            self._b_usar.configure(text="Devolver", state="normal", fg_color=COR_AVISO, hover_color="#a8650a")
        elif ocupada:
            pode = api.pode("liberar")
            self._b_usar.configure(text="Liberar", state="normal" if pode else "disabled",
                                   fg_color=COR_INATIVA if pode else COR_DESATIVADO, hover_color="#922b21")
        else:
            livre = bool(s.get("livre")) and api.pode("usar")
            self._b_usar.configure(text="Usar", state="normal" if livre else "disabled",
                                   fg_color=COR_ATIVA if livre else COR_DESATIVADO, hover_color="#24804a")


class BlocoCertificado(ctk.CTkFrame):
    """Um certificado: cabeçalho com a contagem e os botões, e os cartões das sessões."""

    COLUNAS = 5

    def __init__(self, pai, app, cert: dict, numeros: list[int]):
        super().__init__(pai, corner_radius=10)
        self.cert = cert
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(topo, text=f"{cert['id']}. {cert['nome']}", font=ctk.CTkFont(size=14, weight="bold")).pack(side="left")
        ctk.CTkLabel(topo, text=f"  {cert['razao_social']} · {cert['cnpj']}", text_color="gray60",
                     font=ctk.CTkFont(size=11)).pack(side="left")
        self._b_verificar = ctk.CTkButton(topo, text="Verificar certificado", width=140, height=26,
                                          command=lambda: app.verificar_certificado(cert))
        self._b_verificar.pack(side="right")
        self._b_logar = ctk.CTkButton(topo, text="Logar pendentes", width=120, height=26, fg_color=COR_LOGAR,
                                      command=lambda: app.logar_pendentes(cert))
        self._b_logar.pack(side="right", padx=6)
        self._contagem = ctk.CTkLabel(topo, text="", font=ctk.CTkFont(size=12))
        self._contagem.pack(side="right", padx=10)
        grade = ctk.CTkFrame(self, fg_color="transparent")
        grade.pack(fill="x", padx=8, pady=(0, 8))
        self.cartoes = {}
        for i, n in enumerate(numeros):
            cartao = CartaoSessao(grade, app, cert, n)
            cartao.grid(row=i // self.COLUNAS, column=i % self.COLUNAS, padx=4, pady=4, sticky="nsew")
            self.cartoes[n] = cartao
        for c in range(min(self.COLUNAS, len(numeros))):
            grade.grid_columnconfigure(c, weight=1, uniform="sessoes")

    def atualizar(self, bloco: dict):
        k = bloco["contagem"]
        cor = COR_INATIVA if k["livres"] + k["ocupadas"] + k.get("verificando", 0) == 0 else (
            COR_AVISO if k["inativas"] + k["sem_login"] else COR_ATIVA)
        self._contagem.configure(text=texto_contagem(k), text_color=cor)
        habilitar(self._b_verificar, api.pode("verificar"))
        habilitar(self._b_logar, api.pode("logar"), COR_LOGAR)
        for s in bloco["sessoes"]:
            if s["sessao"] in self.cartoes:
                self.cartoes[s["sessao"]].atualizar(s)


# ── App ───────────────────────────────────────────────────────────────────────

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Receita — Sessões  ·  API {CONFIG['api_url']}")
        self.geometry("1320x820")
        self.minsize(1050, 620)
        self._ocupado    = False
        self._login      = None          # ChromeLogin em andamento
        self._login_alvo = None          # (cert, n)
        self._capturando = False
        self._fila       = []            # (cert, n) esperando login ("Logar pendentes")
        self._logados    = set()         # certificados logados na sequência atual (verificados no fim)
        self._dados      = None          # GET /api/sessions
        self._blocos     = {}            # id do certificado → BlocoCertificado
        self._estrutura  = None
        self._minhas     = {}            # (cert, n) → {"token", "chrome"}: "Usar sessão" deste app
        self._google     = None          # ChromeGoogle da criação de sessão Google em andamento
        self._google_alvo = None         # None = sessão Google nova; n = recriar a sessão n
        self._google_capturando = False
        self._google_dados = None        # GET /api/google/sessoes
        self._carregando = False
        self._usuario    = None          # quem entrou: {id, email, nome, papel, permissoes} (None = app bloqueado)
        self._aba        = ABA_SESSOES
        self._perdendo   = False         # já avisando que a sessão caiu (não abre dois diálogos)
        self.atividade   = Atividade(self)
        self._auto       = LoginAutomatico(
            api, capturar_login, PERFIS_DIR, PASTA_AUTO, URL_AUTORIZACOES, self._evento_auto,
            pode_logar=lambda: self._login is None, erros_fatais=(SessaoExpirada,))
        self._auto_checks = {}           # id do certificado → BooleanVar (certificados do login automático)
        self._auto_estrutura = None

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ── Topo: saudação + quem entrou + Entrar/Sair ──
        topo = ctk.CTkFrame(self, height=58, corner_radius=0)
        topo.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._saudacao = ctk.CTkLabel(topo, text="🔒 Entre com o seu usuário para usar o app",
                                      font=ctk.CTkFont(size=18, weight="bold"))
        self._saudacao.pack(side="left", padx=20, pady=12)
        self._b_sair = ctk.CTkButton(topo, text="Entrar", width=110, fg_color="gray40", hover_color="gray30",
                                     command=self._entrar_ou_sair)
        self._b_sair.pack(side="right", padx=16)
        self._papel = ctk.CTkLabel(topo, text="", text_color="gray55")
        self._papel.pack(side="right", padx=4)

        # ── Painel lateral ──
        lateral = ctk.CTkFrame(self, width=210, corner_radius=0)
        lateral.grid(row=1, column=0, sticky="ns")
        lateral.grid_propagate(False)
        ctk.CTkLabel(lateral, text="Receita Federal", font=ctk.CTkFont(size=16, weight="bold")).pack(
            anchor="w", padx=18, pady=(18, 0))
        ctk.CTkLabel(lateral, text="Gerenciador de sessões", text_color="gray60").pack(anchor="w", padx=18, pady=(0, 14))
        self._nav = {}
        for nome in PAGINAS:
            b = ctk.CTkButton(lateral, text=nome, anchor="w", height=38, corner_radius=8,
                              font=ctk.CTkFont(size=14), fg_color="transparent",
                              text_color=("gray10", "gray90"), hover_color=("gray75", "gray25"),
                              command=lambda n=nome: self.mostrar(n))
            b.pack(fill="x", padx=10, pady=2)
            self._nav[nome] = b
        self._api_info = ctk.CTkLabel(lateral, text=f"API\n{CONFIG['api_url']}", justify="left",
                                      text_color="gray55", font=ctk.CTkFont(size=11), wraplength=180)
        self._api_info.pack(side="bottom", anchor="w", padx=18, pady=14)

        # ── Conteúdo: as páginas ficam empilhadas na mesma célula ──
        conteudo = ctk.CTkFrame(self, fg_color="transparent")
        conteudo.grid(row=1, column=1, sticky="nsew", padx=16, pady=(12, 0))
        conteudo.grid_rowconfigure(0, weight=1)
        conteudo.grid_columnconfigure(0, weight=1)
        self._estilo_tabelas()
        self._paginas = {}
        for nome, montar in ((ABA_SESSOES, self._montar_sessoes), (ABA_RESERVAS, self._montar_reservas),
                             (ABA_GOOGLE, self._montar_google), (ABA_AUTO, self._montar_auto)):
            pagina = ctk.CTkFrame(conteudo, fg_color="transparent")
            pagina.grid(row=0, column=0, sticky="nsew")
            montar(pagina)
            self._paginas[nome] = pagina

        # Cobertura do app bloqueado (ninguém entrou): navega pelas páginas, mas não vê nada
        self._bloqueio = ctk.CTkFrame(conteudo, corner_radius=12)
        self._bloqueio.grid(row=0, column=0, sticky="nsew")
        caixa = ctk.CTkFrame(self._bloqueio, fg_color="transparent")
        caixa.place(relx=0.5, rely=0.45, anchor="center")
        ctk.CTkLabel(caixa, text="🔒", font=ctk.CTkFont(size=48)).pack()
        ctk.CTkLabel(caixa, text="Conteúdo bloqueado", font=ctk.CTkFont(size=20, weight="bold")).pack(pady=(4, 2))
        ctk.CTkLabel(caixa, text="Entre com o seu e-mail e senha do login central do grupo.",
                     text_color="gray60").pack()
        ctk.CTkButton(caixa, text="Entrar", width=160, command=self.entrar).pack(pady=14)

        self._status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=1200)
        self._status.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(4, 8))

        self.protocol("WM_DELETE_WINDOW", self.ao_fechar)
        # Atividade: qualquer tecla/mouse no app conta como "ativo"; minimizado conta como ocioso
        for evento in ("<Any-KeyPress>", "<Motion>", "<Button>", "<MouseWheel>"):
            self.bind_all(evento, self.atividade.houve_input, add="+")
        self.bind("<Unmap>", lambda e: e.widget is self and (self.atividade.fechar(), self.atividade.enviar("ocioso")))
        self.bind("<Map>", lambda e: e.widget is self and api.logado and (self.atividade.houve_input(),
                                                                          self.atividade.abrir(self._aba)))
        self.mostrar(ABA_SESSOES)
        self.after(INTERVALO_MS, self._tick)
        self.after(RENOVAR_USO_S * 1000, self._renovar_minhas)
        self.after(ATIVIDADE_MS, self.atividade.tick)
        self.after(400, self.entrar)

    # ── Entrada (login central) ──────────────────────────────────────────────

    @property
    def bloqueado(self) -> bool:
        return self._usuario is None

    def pode(self, acao: str, avisar: bool = True) -> bool:
        """Confere a permissão antes de uma ação (a API confere de novo; aqui é só para avisar cedo)."""
        if api.pode(acao):
            return True
        if avisar:
            self.status(f"Seu papel ({(self._usuario or {}).get('papel', '—')}) não permite isso. "
                        f"Peça ao administrador do apusers.")
        return False

    def _entrar_ou_sair(self):
        return self.sair() if not self.bloqueado else self.entrar()

    def entrar(self, aviso: str = ""):
        """Pede e-mail + senha do login central. O token fica só na memória: ao abrir o app, pede de novo."""
        if not self.bloqueado:
            return
        dialogo = DialogEntrar(self, CONFIG.get("ultimo_email", ""), aviso)
        self.wait_window(dialogo)
        try:
            if not self.winfo_exists():
                return
        except TclError:                              # o app foi fechado com a entrada aberta
            return
        if not dialogo.resultado:
            self.status("App bloqueado: clique em 'Entrar' e use o seu e-mail e senha do login central.")
            return
        self._usuario = dialogo.resultado
        CONFIG["ultimo_email"] = self._usuario["email"]
        try:
            salvar_env_local("ULTIMO_EMAIL", self._usuario["email"])
        except OSError:
            pass
        self._saudacao.configure(text=saudacao(self._usuario["nome"].split(" ")[0]))
        self._papel.configure(text=f"{self._usuario['email']} · {self._usuario['papel']}")
        self._b_sair.configure(text="Sair")
        self._bloqueio.grid_remove()
        self._aplicar_permissoes()
        self.mostrar(self._aba)
        self.atividade.houve_input()
        self.atividade.abrir(self._aba)
        self.atividade.enviar("ativo")
        self._conferir_api()

    def _aplicar_permissoes(self):
        habilitar(self._b_logar_pendentes, api.pode("logar"), COR_LOGAR)
        habilitar(self._b_verificar_todas, api.pode("verificar"))
        habilitar(self._b_liberar_sel, api.pode("liberar"), COR_INATIVA)
        habilitar(self._b_google_criar, api.pode("logar"), COR_LOGAR)
        habilitar(self._b_google_recriar, api.pode("logar"))
        habilitar(self._b_google_verificar, api.pode("verificar"))
        habilitar(self._b_google_verificar_todas, api.pode("verificar"))
        habilitar(self._b_google_liberar, api.pode("liberar"), COR_INATIVA)
        habilitar(self._b_google_apagar, api.pode("apagar"), COR_INATIVA)
        self._botoes_auto()
        if self._dados:
            self._exibir(self._dados, silencioso=True)

    def _bloquear(self):
        self.atividade.fechar()
        self._usuario = None
        self._saudacao.configure(text="🔒 Entre com o seu usuário para usar o app")
        self._papel.configure(text="")
        self._b_sair.configure(text="Entrar")
        self._bloqueio.grid()
        self._bloqueio.tkraise()

    def sair(self):
        """Botão 'Sair': devolve as sessões do 'Usar sessão', encerra a sessão no apusers e bloqueia."""
        texto = "Sair do app?"
        if self._minhas:
            texto += f"\n\nVocê está usando {len(self._minhas)} sessão(ões): elas serão devolvidas."
        if self._login:
            texto += "\n\nO login em andamento será cancelado."
        if self._google:
            texto += "\n\nA criação da sessão Google em andamento será cancelada."
        if self._auto.rodando:
            texto += "\n\nO login automático será parado."
        if not messagebox.askyesno("Sair", texto):
            return
        if self._login:
            self._fim_login("Login cancelado (saiu do app).", avisar=False)
        if self._google:
            self._fim_google("", avisar=False)
        self._parar_auto(esperar=True)
        self._devolver_todas()
        self.atividade.fechar()
        self.atividade.enviar("saiu", sincrono=True)
        threading.Thread(target=api.sair, daemon=True).start()
        self._bloquear()
        self.status("Você saiu. Clique em 'Entrar' para usar o app de novo.")
        self.after(200, self.entrar)

    def _sessao_perdida(self, mensagem: str):
        """O login venceu ou o acesso foi tirado no apusers: bloqueia e pede para entrar de novo.
        As sessões do 'Usar sessão' continuam reservadas: depois de entrar, o app volta a renová-las."""
        if self.bloqueado or self._perdendo:
            return
        self._perdendo = True
        self._bloquear()
        self.status(f"Sua sessão no app terminou: {mensagem}")
        self.after(100, lambda: (setattr(self, "_perdendo", False), self.entrar(aviso=mensagem)))

    def _conferir_api(self):
        """Avisa se a API da VM está desatualizada (sem várias sessões / reservas)."""
        def fim(res, erro):
            if erro:
                self._api_info.configure(text=f"API\n{CONFIG['api_url']}\n✗ fora do ar", text_color=COR_INATIVA)
                return
            faltando = RECURSOS_NECESSARIOS - set(res.get("recursos") or [])
            if not faltando and not (res.get("login_central") or {}).get("configurado"):
                self._api_info.configure(text=f"API\n{CONFIG['api_url']}\n⚠ login central desligado", text_color=COR_AVISO)
                return
            if faltando:
                self._api_info.configure(text=f"API\n{CONFIG['api_url']}\n⚠ desatualizada", text_color=COR_AVISO)
                messagebox.showwarning("API desatualizada", (
                    f"A API em {CONFIG['api_url']} é de uma versão antiga e não tem: {', '.join(sorted(faltando))}.\n\n"
                    "Na VM, na pasta do projeto, rode:\n"
                    "    git pull origin master\n    docker compose up -d --build"))
            else:
                self._api_info.configure(
                    text=f"API\n{CONFIG['api_url']}\n✓ versão {res.get('versao')}\n"
                         f"{res.get('sessoes_por_certificado')} sessões por certificado", text_color=COR_ATIVA)
        self.em_thread(api.health, fim)

    # ── Navegação ─────────────────────────────────────────────────────────────

    def mostrar(self, nome: str):
        if nome != self._aba and not self.bloqueado:
            self.atividade.abrir(nome)
            self.atividade.enviar("ativo")
        self._aba = nome
        self._paginas[nome].tkraise()
        for n, b in self._nav.items():
            b.configure(fg_color=COR_LOGAR if n == nome else "transparent",
                        text_color="white" if n == nome else ("gray10", "gray90"))
        if self.bloqueado:
            self._bloqueio.tkraise()
            return
        self.carregar()

    def _tick(self):
        """Atualiza a página aberta de tempos em tempos (sem atrapalhar uma operação em andamento)."""
        try:
            if not self.bloqueado and not self._ocupado:
                self.carregar(silencioso=True)
        finally:
            self.after(INTERVALO_MS, self._tick)

    # ── Montagem ──────────────────────────────────────────────────────────────

    def _montar_sessoes(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Sessões Certificado", font=ctk.CTkFont(size=20, weight="bold")).pack(
            side="left", padx=(0, 16))
        self._b_logar_pendentes = ctk.CTkButton(barra, text="Logar pendentes", width=130, fg_color=COR_LOGAR,
                                                command=lambda: self.logar_pendentes(None))
        self._b_logar_pendentes.pack(side="left")
        self._b_verificar_todas = ctk.CTkButton(barra, text="Verificar todas", width=120, command=self.verificar_todas)
        self._b_verificar_todas.pack(side="left", padx=6)
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self.carregar).pack(side="left")
        self._totais = ctk.CTkLabel(barra, text="", text_color="gray60")
        self._totais.pack(side="left", padx=16)

        # Login em andamento: Capturar sessão / Cancelar (ativos só durante um login)
        login = ctk.CTkFrame(aba)
        login.pack(fill="x", pady=(0, 6))
        self._login_info = ctk.CTkLabel(login, text="Nenhum login em andamento.", anchor="w", text_color="gray55")
        self._login_info.pack(side="left", fill="x", expand=True, padx=12, pady=8)
        self._btn_cancelar = ctk.CTkButton(login, text="Cancelar", width=90, fg_color=COR_DESATIVADO,
                                           hover_color="gray30", state="disabled", command=self.cancelar_login)
        self._btn_cancelar.pack(side="right", padx=(6, 12))
        self._btn_capturar = ctk.CTkButton(login, text="Capturar sessão", width=150, fg_color=COR_DESATIVADO,
                                           hover_color="#24804a", state="disabled", command=self.capturar_sessao)
        self._btn_capturar.pack(side="right")

        self._lista = ctk.CTkScrollableFrame(aba)
        self._lista.pack(fill="both", expand=True)

    def _montar_reservas(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Reservas", font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=(0, 16))
        self._reservas_info = ctk.CTkLabel(barra, text="—", font=ctk.CTkFont(weight="bold"))
        self._reservas_info.pack(side="left")
        self._b_liberar_sel = ctk.CTkButton(barra, text="Liberar selecionada", width=150, fg_color=COR_INATIVA,
                                            hover_color="#922b21", command=self.liberar_selecionada)
        self._b_liberar_sel.pack(side="right")
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self.carregar).pack(side="right", padx=6)
        ctk.CTkLabel(aba, anchor="w", justify="left", wraplength=1050, text_color="gray60", text=(
            "Sessões em uso pelas automações (e pelo 'Usar sessão'). Quando a automação conclui, a sessão volta a "
            "ficar livre. 'Liberar' tira a reserva de uma automação travada: a sessão é verificada antes de voltar."
        )).pack(fill="x")
        self._tab_reservas = self._tabela(aba, [
            ("certificado", "Certificado", 200), ("sessao", "Sessão", 70), ("cliente", "Automação", 280),
            ("inicio", "Desde", 110), ("uso", "Em uso há", 90), ("vence", "Vence", 150)])
        ctk.CTkLabel(aba, text="Esperando sessão livre", anchor="w",
                     font=ctk.CTkFont(size=15, weight="bold")).pack(fill="x", pady=(10, 0))
        self._tab_espera = self._tabela(aba, [
            ("certificado", "Certificado", 200), ("posicao", "Posição", 70), ("cliente", "Automação", 280),
            ("desde", "Esperando desde", 160)], altura=6)

    def _montar_google(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Sessões Google", font=ctk.CTkFont(size=20, weight="bold")).pack(
            side="left", padx=(0, 16))
        self._google_totais = ctk.CTkLabel(barra, text="", text_color="gray60")
        self._google_totais.pack(side="left")
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self.carregar).pack(side="right")
        self._b_google_verificar_todas = ctk.CTkButton(barra, text="Verificar todas", width=120,
                                                       command=self.verificar_google_todas)
        self._b_google_verificar_todas.pack(side="right", padx=6)
        ctk.CTkLabel(aba, anchor="w", justify="left", wraplength=1050, text_color="gray60", text=(
            "Sessões do navegador Google Chrome, sem certificado e sem login, para as automações (até 30). "
            "'Criar sessão' abre um Chrome limpo na página abaixo; quando ela terminar de carregar, clique em "
            "'Capturar sessão'. As automações reservam essas sessões em /api/google/reservas."
        )).pack(fill="x")

        criar = ctk.CTkFrame(aba, fg_color="transparent")
        criar.pack(fill="x", pady=(8, 6))
        ctk.CTkLabel(criar, text="Página:").pack(side="left", padx=(0, 6))
        self._google_url = ctk.CTkEntry(criar, width=520)
        self._google_url.insert(0, URL_GOOGLE_PADRAO)
        self._google_url.pack(side="left")
        self._google_url.bind("<Return>", lambda _e: self.criar_sessao_google())
        self._b_google_criar = ctk.CTkButton(criar, text="Criar sessão", width=130, fg_color=COR_LOGAR,
                                             command=self.criar_sessao_google)
        self._b_google_criar.pack(side="left", padx=8)

        # Criação em andamento: Capturar sessão / Cancelar (ativos só durante uma criação)
        captura = ctk.CTkFrame(aba)
        captura.pack(fill="x", pady=(0, 6))
        self._google_info = ctk.CTkLabel(captura, text="Nenhuma criação em andamento.", anchor="w", text_color="gray55")
        self._google_info.pack(side="left", fill="x", expand=True, padx=12, pady=8)
        self._b_google_cancelar = ctk.CTkButton(captura, text="Cancelar", width=90, fg_color=COR_DESATIVADO,
                                                hover_color="gray30", state="disabled", command=self.cancelar_google)
        self._b_google_cancelar.pack(side="right", padx=(6, 12))
        self._b_google_capturar = ctk.CTkButton(captura, text="Capturar sessão", width=150, fg_color=COR_DESATIVADO,
                                                hover_color="#24804a", state="disabled",
                                                command=self.capturar_sessao_google)
        self._b_google_capturar.pack(side="right")

        acoes = ctk.CTkFrame(aba, fg_color="transparent")
        acoes.pack(fill="x", pady=(4, 0))
        ctk.CTkLabel(acoes, text="Selecionada:", text_color="gray60").pack(side="left", padx=(0, 6))
        self._b_google_recriar = ctk.CTkButton(acoes, text="Recriar", width=90,
                                               command=lambda: self.criar_sessao_google(recriar=True))
        self._b_google_recriar.pack(side="left")
        self._b_google_verificar = ctk.CTkButton(acoes, text="Verificar", width=90, command=self.verificar_google)
        self._b_google_verificar.pack(side="left", padx=6)
        self._b_google_liberar = ctk.CTkButton(acoes, text="Liberar", width=90, fg_color=COR_INATIVA,
                                               hover_color="#922b21", command=self.liberar_google)
        self._b_google_liberar.pack(side="left")
        self._b_google_apagar = ctk.CTkButton(acoes, text="Apagar", width=90, fg_color=COR_INATIVA,
                                              hover_color="#922b21", command=self.apagar_google)
        self._b_google_apagar.pack(side="left", padx=6)
        self._tab_google = self._tabela(aba, [
            ("sessao", "Sessão", 70), ("status", "Status", 110), ("cliente", "Situação", 340),
            ("criada", "Criada em", 110), ("por", "Capturada por", 240), ("verificada", "Verificada", 110),
            ("usos", "Usos", 60)])
        self._tab_google.bind("<Double-1>", lambda _e: self.verificar_google())

    def _estilo_tabelas(self):
        escuro = ctk.get_appearance_mode() == "Dark"
        try:
            escala = self._get_widget_scaling()
        except Exception:
            escala = 1.0
        estilo = ttk.Style(self)
        estilo.theme_use("clam")
        fundo, texto, cabeca = ("#2b2b2b", "#dce4ee", "#1f1f1f") if escuro else ("#ffffff", "#1a1a1a", "#e3e3e3")
        estilo.configure("Treeview", background=fundo, fieldbackground=fundo, foreground=texto,
                         rowheight=int(26 * escala), borderwidth=0, font=("Segoe UI", 10))
        estilo.configure("Treeview.Heading", background=cabeca, foreground=texto, relief="flat",
                         font=("Segoe UI", 10, "bold"))
        estilo.map("Treeview", background=[("selected", "#1f6aa5")], foreground=[("selected", "#ffffff")])
        estilo.map("Treeview.Heading", background=[("active", cabeca)])
        self._cores_tag = {"ruim": "#e05a4a" if escuro else "#b03020", "neutro": "gray60"}

    def _tabela(self, pai, colunas: list[tuple], altura: int | None = None) -> ttk.Treeview:
        quadro = ctk.CTkFrame(pai, fg_color="transparent")
        quadro.pack(fill="both", expand=altura is None, pady=(6, 0))
        tabela = ttk.Treeview(quadro, columns=[c[0] for c in colunas], show="headings", selectmode="browse",
                              **({"height": altura} if altura else {}))
        for chave, titulo, largura in colunas:
            tabela.heading(chave, text=titulo, anchor="w")
            tabela.column(chave, width=largura, minwidth=40, anchor="w", stretch=chave == "cliente")
        rolagem = ctk.CTkScrollbar(quadro, command=tabela.yview)
        tabela.configure(yscrollcommand=rolagem.set)
        rolagem.pack(side="right", fill="y")
        tabela.pack(side="left", fill="both", expand=True)
        for tag, cor in self._cores_tag.items():
            tabela.tag_configure(tag, foreground=cor)
        return tabela

    # ── Helpers ───────────────────────────────────────────────────────────────

    def status(self, texto: str):
        self._status.configure(text=texto)

    def em_thread(self, trabalho, ao_terminar):
        def rodar():
            try:
                res, err = trabalho(), None
            except Exception as e:
                res, err = None, e

            def fim():
                ao_terminar(res, err)
                if isinstance(err, SessaoExpirada):
                    self._sessao_perdida(str(err))
            self.after(0, fim)
        threading.Thread(target=rodar, daemon=True).start()

    def _ocupar(self) -> bool:
        if self._ocupado:
            self.status("Aguarde a operação atual terminar.")
            return False
        self._ocupado = True
        return True

    def minha_reserva(self, cert_id: int, n: int) -> bool:
        return (cert_id, n) in self._minhas

    def _sessao(self, cert_id: int, n: int) -> dict | None:
        for b in (self._dados or {}).get("certificados", []):
            if b["certificado"]["id"] == cert_id:
                return next((s for s in b["sessoes"] if s["sessao"] == n), None)
        return None

    # ── Carregar ──────────────────────────────────────────────────────────────

    def carregar(self, silencioso: bool = False):
        if self.bloqueado or self._carregando:
            return
        self._carregando = True
        aba = self._aba
        if not silencioso:
            o_que = {ABA_RESERVAS: "reservas", ABA_GOOGLE: "sessões Google"}.get(aba, "sessões")
            self.status(f"Buscando {o_que} em {CONFIG['api_url']}...")

        def fim(res, erro):
            self._carregando = False
            if aba == ABA_RESERVAS:
                self._exibir_reservas(res, erro)
                if not erro and not silencioso:
                    self.status(f"Atualizado {datetime.now():%H:%M:%S}")
            elif aba == ABA_GOOGLE:
                self._exibir_google(res, erro, silencioso)
            elif aba == ABA_AUTO:
                self._exibir_auto(res, erro, silencioso)
            else:
                self._exibir(res, erro, silencioso)
        trabalho = {ABA_RESERVAS: api.reservas, ABA_GOOGLE: api.google_sessoes}.get(aba, api.sessions)
        self.em_thread(trabalho, fim)

    def _exibir(self, dados, erro=None, silencioso: bool = False):
        if erro:
            if not isinstance(erro, SessaoExpirada):
                self.status(f"Erro ao falar com a API: {erro}")
            return
        self._dados = dados
        estrutura = [(b["certificado"]["id"], len(b["sessoes"])) for b in dados["certificados"]]
        if estrutura != self._estrutura:          # primeira vez (ou mudou o número de sessões): monta
            for w in self._lista.winfo_children():
                w.destroy()
            self._blocos = {}
            for b in dados["certificados"]:
                bloco = BlocoCertificado(self._lista, self, b["certificado"], [s["sessao"] for s in b["sessoes"]])
                bloco.pack(fill="x", padx=4, pady=5)
                self._blocos[b["certificado"]["id"]] = bloco
            self._estrutura = estrutura
        for b in dados["certificados"]:
            self._blocos[b["certificado"]["id"]].atualizar(b)
        t = dados["totais"]
        self._totais.configure(text=f"{t['total']} sessões: {texto_contagem(t)}")
        if not silencioso:
            self.status(f"Atualizado {datetime.now():%H:%M:%S}")

    def _exibir_reservas(self, dados, erro=None):
        if erro:
            self.status(f"Erro ao buscar as reservas: {erro}")
            return
        t = dados["totais"]
        self._reservas_info.configure(text=f"{t['ocupadas']} em uso · {t['livres']} livre(s) · {t['esperando']} esperando")
        tab = self._tab_reservas
        selecionada = tab.selection()
        tab.delete(*tab.get_children())
        for c in dados["certificados"]:
            cert = c["certificado"]
            for r in c["reservas"]:
                vence = formatar_data(r.get("expira_em")) + (" (renovada)" if r.get("renovada_em") else "")
                tab.insert("", "end", iid=f"{cert['id']}|{r['sessao']}", values=(
                    f"{cert['id']}. {cert['nome']}", r["sessao"], r.get("cliente"), formatar_data(r.get("inicio")),
                    duracao_desde(r.get("inicio")), vence))
        if selecionada and tab.exists(selecionada[0]):
            tab.selection_set(selecionada[0])
        esp = self._tab_espera
        esp.delete(*esp.get_children())
        for c in dados["certificados"]:
            cert = c["certificado"]
            for e in c["esperando"]:
                esp.insert("", "end", values=(f"{cert['id']}. {cert['nome']}", e["posicao"], e["cliente"],
                                              f"{formatar_data(e['desde'])} ({duracao_desde(e['desde'])})"))

    # ── Verificar ─────────────────────────────────────────────────────────────

    def verificar(self, cert: dict, n: int):
        if not self.pode("verificar") or not self._ocupar():
            return
        self.status(f"A API está abrindo a página com a sessão {n} de '{cert['nome']}'...")
        self.atividade.definir(f"Verificando {cert['id']}. {cert['nome']} · sessão {n}")

        def fim(res, erro):
            self._ocupado = False
            self.atividade.definir(None)
            if erro:
                self.status(f"Erro ao verificar a sessão {n} de '{cert['nome']}': {erro}")
            else:
                self.status(f"'{cert['nome']}' · sessão {n}: " + ("ATIVA" if res["ativa"] else f"INATIVA — {res.get('motivo')}"))
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.verificar(cert["id"], n), fim)

    def verificar_certificado(self, cert: dict):
        if not self.pode("verificar") or not self._ocupar():
            return
        self.status(f"A API está verificando as sessões de '{cert['nome']}'...")
        self.atividade.definir(f"Verificando o certificado {cert['id']}. {cert['nome']}")

        def fim(res, erro):
            self._ocupado = False
            self.atividade.definir(None)
            self.status(f"Erro ao verificar '{cert['nome']}': {erro}" if erro
                        else f"'{cert['nome']}': {texto_contagem(res['contagem'])}")
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.verificar_certificado(cert["id"]), fim)

    def verificar_todas(self):
        if not self.pode("verificar") or not self._ocupar():
            return
        self.status("A API está verificando todas as sessões (pode levar alguns minutos)...")
        self.atividade.definir("Verificando todas as sessões")

        def fim(res, erro):
            self._ocupado = False
            self.atividade.definir(None)
            self._exibir(res, erro, silencioso=True)
            if not erro:
                self.status(f"Verificação concluída: {texto_contagem(res['totais'])}")
        self.em_thread(api.verificar_todas, fim)

    # ── Login ─────────────────────────────────────────────────────────────────
    #   Logar → abre o Chrome → operador faz o login gov.br → clica em "Capturar sessão"
    #   → app captura e envia para a sessão escolhida → API testa. Deu certo: fecha o Chrome
    #   (e segue a fila). Não deu: o Chrome fica aberto para tentar capturar de novo ou cancelar.

    def _barra_login(self, texto: str, ativo: bool):
        self._login_info.configure(text=texto, text_color=("gray10", "gray90") if ativo else "gray55")
        self._btn_capturar.configure(state="normal" if ativo else "disabled",
                                     fg_color=COR_ATIVA if ativo else COR_DESATIVADO)
        self._btn_cancelar.configure(state="normal" if ativo else "disabled",
                                     fg_color="gray40" if ativo else COR_DESATIVADO)

    def logar_pendentes(self, cert: dict | None):
        """Loga em sequência as sessões inativas ou sem login: todas do certificado 1 (sessão 1, 2...),
        depois todas do certificado 2, e assim por diante. cert = só as daquele certificado."""
        if not self.pode("logar"):
            return
        if self._ocupado:
            return self.status("Aguarde a operação atual terminar (ou cancele o login em andamento).")
        if not self._dados:
            self.status("Carregando as sessões... tente de novo em instantes.")
            return self.carregar()
        fila = [(b["certificado"], s["sessao"]) for b in self._dados["certificados"]
                if cert is None or b["certificado"]["id"] == cert["id"]
                for s in b["sessoes"] if pendente(s)]
        if not fila:
            self.status("Nenhuma sessão pendente: todas estão livres ou ocupadas.")
            return
        por_cert = {}
        for c, n in fila:
            por_cert.setdefault((c["id"], c["nome"]), []).append(str(n))
        resumo = "\n".join(f"  {cid}. {nome}: sessões {', '.join(ns)}" for (cid, nome), ns in por_cert.items())
        if not messagebox.askyesno("Logar pendentes",
                                   f"Logar em sequência {len(fila)} sessão(ões)?\n\n{resumo}\n\n"
                                   f"Para cada uma, o Chrome abre limpo: faça o login gov.br com o certificado "
                                   f"indicado e clique em 'Capturar sessão'."):
            return
        self._fila = fila[1:]
        self._logados = set()
        self.logar(*fila[0], em_sequencia=True)

    def logar(self, cert: dict, n: int, em_sequencia: bool = False):
        if not self.pode("logar"):
            return
        if self._auto.logando:
            self._fila = []
            return self.status("O login automático está logando uma sessão agora (com a seleção automática do "
                               "certificado ligada no Chrome). Espere ele terminar, ou pare o robô, e tente de novo.")
        if not self._ocupar():
            return
        self.atividade.definir(f"Logando {cert['id']}. {cert['nome']} · sessão {n}")
        if not em_sequencia:
            self._fila, self._logados = [], set()
        login = self._login = ChromeLogin(cert["id"], n)
        self._login_alvo = (cert, n)
        self.status(f"Abrindo o Chrome para '{cert['nome']}' · sessão {n}...")

        def aberto(_res, erro):
            if erro:
                return self._fim_login(f"Erro ao abrir o Chrome: {erro}")
            restantes = f"  ·  depois desta: {len(self._fila)} na fila" if self._fila else ""
            self._barra_login(f"Login em andamento: {cert['id']}. {cert['nome']} ({cert['cnpj']}) · "
                              f"SESSÃO {n}{restantes}", True)
            self.status(f"Faça o login gov.br com o certificado {cert['razao_social']} ({cert['cnpj']}). "
                        f"Quando a página 'Minhas Autorizações de Acesso' abrir, clique em 'Capturar sessão'.")
            threading.Thread(target=self._vigiar, args=(login,), daemon=True).start()
        self.em_thread(login.abrir, aberto)

    def _vigiar(self, login: ChromeLogin):
        """Acompanha o Chrome do login: avisa quando a página abriu, cancela se ele for fechado."""
        fim, sem_chrome, avisou = time.time() + ESPERA_LOGIN_S, 0, False
        while time.time() < fim and self._login is login:
            time.sleep(2)
            if self._capturando:
                continue
            if login.abas() is None:
                sem_chrome += 1
                if sem_chrome >= 3 and self._login is login:
                    return self.after(0, lambda: self._fim_login("Chrome fechado — login cancelado."))
                continue
            sem_chrome = 0
            if not avisou and login.na_pagina_autorizacoes():
                avisou = True
                self.after(0, lambda: self.status(
                    "Página 'Minhas Autorizações de Acesso' aberta — clique em 'Capturar sessão'."))
        if self._login is login:
            self.after(0, lambda: self._fim_login(f"Login cancelado: {ESPERA_LOGIN_S // 60} min sem captura."))

    def capturar_sessao(self):
        login, alvo = self._login, self._login_alvo
        if not login or self._capturando:
            return
        self._capturando = True
        self._btn_capturar.configure(state="disabled")
        self.status(f"Capturando a sessão {alvo[1]} de '{alvo[0]['nome']}'...")

        def fim(dados, erro):
            if self._login is not login:
                return
            if erro:
                return self._falha_captura(f"Não deu para capturar: {erro}")
            self._conferir_e_enviar(alvo, dados)
        self.em_thread(login.capturar, fim)

    def _conferir_e_enviar(self, alvo: tuple, dados: dict):
        cert, n = alvo
        titular = dados.get("titular_cnpj")
        if titular and titular != so_digitos(cert["cnpj"]):
            dono = next((b for b in (self._dados or {}).get("certificados", [])
                         if so_digitos(b["certificado"]["cnpj"]) == titular), None)
            if not dono:
                return self._falha_captura(f"O login entrou com o CNPJ {titular}, que não é de nenhum "
                                           f"certificado cadastrado. Nada foi enviado.")
            livre = next((s["sessao"] for s in dono["sessoes"] if pendente(s)), None)
            outro = dono["certificado"]
            if livre is None:
                return self._falha_captura(f"Você logou com {outro['nome']} ({outro['cnpj']}), não com "
                                           f"{cert['nome']}, e {outro['nome']} não tem sessão pendente. Nada foi enviado.")
            if not messagebox.askyesno(
                    "Certificado diferente",
                    f"Você logou com {outro['nome']} ({outro['cnpj']}), não com {cert['nome']}.\n\n"
                    f"Salvar este login na sessão {livre} de {outro['nome']}?"):
                return self._falha_captura("Nada foi enviado (certificado diferente do pedido).")
            cert, n = outro, livre
            self._fila = [(c, m) for c, m in self._fila if (c["id"], m) != (cert["id"], n)]
        elif not titular:
            self.status("Aviso: não consegui ler o CNPJ logado no cabeçalho da página — enviando mesmo assim.")

        self.status(f"Enviando a sessão {n} de '{cert['nome']}' para a API ({len(dados['cookies'])} cookies) "
                    f"— a API está testando...")

        def fim(res, erro):
            if erro:
                return self._falha_captura(f"A API recusou o login da sessão {n} de '{cert['nome']}': {erro}")
            if res["ativa"]:
                self._logados.add(cert["id"])
                return self._fim_login(f"✓ '{cert['nome']}' · sessão {n} ativa na API.", sucesso=True)
            self._falha_captura(f"A API recebeu o login da sessão {n} de '{cert['nome']}', mas não conseguiu "
                                f"usar a sessão: {res.get('motivo')}")
        self.em_thread(lambda: api.enviar_login(cert["id"], n, dados), fim)

    def _falha_captura(self, mensagem: str):
        """Captura não serviu: o Chrome continua aberto para tentar de novo ou cancelar."""
        self._capturando = False
        if self._login:
            self._btn_capturar.configure(state="normal")
        mensagem += "\n\nO Chrome continua aberto: confira a página e clique em 'Capturar sessão' de novo, ou em 'Cancelar'."
        self.status(mensagem.replace("\n\n", " "))
        messagebox.showwarning("Capturar sessão", mensagem)

    def cancelar_login(self):
        if not self._login:
            return
        texto = "Fechar o Chrome e cancelar este login?"
        if self._fila:
            texto += f"\n\nAs {len(self._fila)} sessão(ões) que estavam na fila também são canceladas."
        if messagebox.askyesno("Cancelar login", texto):
            self._fim_login("Login cancelado.", avisar=False)

    def _fim_login(self, mensagem: str, sucesso: bool = False, avisar: bool = True):
        login, self._login = self._login, None
        self._login_alvo, self._capturando = None, False
        self.atividade.definir(None)
        if login:
            threading.Thread(target=login.fechar, daemon=True).start()
        self._ocupado = False
        self._barra_login("Nenhum login em andamento.", False)
        self.status(mensagem)
        if not sucesso:
            if avisar:
                messagebox.showwarning("Login", mensagem)
            self._fila = []
        self.carregar(silencioso=True)
        if sucesso and self._fila:
            proximo = self._fila.pop(0)
            self.after(2500, lambda: self.logar(*proximo, em_sequencia=True))
        elif sucesso and len(self._logados) > 0 and self._sequencia_terminou():
            self._conferir_logados()

    def _sequencia_terminou(self) -> bool:
        return not self._fila and not self._login

    def _conferir_logados(self):
        """No fim de uma sequência, verifica de novo os certificados logados: confirma que os logins
        novos não derrubaram as sessões anteriores do mesmo certificado."""
        certs = [b["certificado"] for b in (self._dados or {}).get("certificados", [])
                 if b["certificado"]["id"] in self._logados]
        self._logados = set()
        if not certs or not self._ocupar():
            return
        self.status(f"Sequência concluída. Conferindo as sessões de {len(certs)} certificado(s)...")

        def trabalho():
            return [api.verificar_certificado(c["id"]) for c in certs]

        def fim(res, erro):
            self._ocupado = False
            self.carregar(silencioso=True)
            if erro:
                return self.status(f"Sequência concluída, mas a conferência falhou: {erro}")
            caidas = [f"{b['certificado']['nome']}: {b['contagem']['inativas']} inativa(s)"
                      for b in res if b["contagem"]["inativas"]]
            if caidas:
                msg = ("Sequência concluída, mas algumas sessões caíram depois dos logins novos:\n\n"
                       + "\n".join(caidas) + "\n\nUse 'Logar pendentes' para logar de novo.")
                self.status(msg.replace("\n", " "))
                messagebox.showwarning("Logar pendentes", msg)
            else:
                self.status("✓ Sequência concluída: todas as sessões logadas continuam ativas.")
        self.em_thread(trabalho, fim)

    # ── Usar sessão (reserva pelo app) ────────────────────────────────────────

    def usar_sessao(self, cert: dict, n: int):
        """Reserva a sessão na API (fica ocupada por você) e abre um Chrome já logado com ela.
        Quando o Chrome é fechado, o app devolve a sessão."""
        if not self.pode("usar"):
            return
        self.status(f"Reservando a sessão {n} de '{cert['nome']}' e abrindo o Chrome...")

        def trabalho():
            reserva = api.reservar(cert["id"], n, DURACAO_USO_S)
            chrome = ChromeSessao(cert["id"], n, reserva.get("user_agent"))
            self._minhas[(cert["id"], n)] = {"token": reserva["token"], "chrome": chrome}
            try:
                url = chrome.abrir_com(reserva)
            except Exception:
                self._devolver_agora(cert["id"], n)
                raise
            return url, chrome

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao usar a sessão {n} de '{cert['nome']}': {erro}")
                self.carregar(silencioso=True)
                return messagebox.showerror("Usar sessão", str(erro))
            url, chrome = res
            self.carregar(silencioso=True)
            if "acesso.gov.br" in url or "login" in url.lower():
                msg = (f"A sessão {n} de '{cert['nome']}' não abriu: a página foi para o login ({url}). "
                       f"Ela pode ter expirado — use 'Verificar' ou faça o login de novo.")
                self.status(msg)
                return messagebox.showwarning("Usar sessão", msg)
            self.atividade.definir(f"Usando {cert['id']}. {cert['nome']} · sessão {n}")
            self.status(f"✓ Chrome aberto com a sessão {n} de '{cert['nome']}' (reservada para você). "
                        f"Ao fechar o Chrome, a sessão é devolvida." + (f" ({chrome.aviso})" if chrome.aviso else ""))
            threading.Thread(target=self._vigiar_uso, args=(cert["id"], n, chrome), daemon=True).start()
        self.em_thread(trabalho, fim)

    def _vigiar_uso(self, cert_id: int, n: int, chrome: ChromeSessao):
        """Devolve a sessão quando o Chrome do "Usar sessão" é fechado."""
        fechado = 0
        while (self._minhas.get((cert_id, n)) or {}).get("chrome") is chrome:
            time.sleep(3)
            fechado = fechado + 1 if chrome.abas() is None else 0
            if fechado >= 2:
                self._devolver_agora(cert_id, n)
                self.after(0, lambda: (self.status(f"Chrome fechado: sessão {n} do certificado {cert_id} devolvida."),
                                       self.carregar(silencioso=True)))
                return

    def _devolver_agora(self, cert_id: int, n: int):
        """Conclui a reserva deste app (síncrono: chamar fora da thread da interface)."""
        minha = self._minhas.pop((cert_id, n), None)
        if minha:
            try:
                api.concluir(minha["token"])
            except Exception:
                pass
            if not self._minhas:
                self.after(0, lambda: self.atividade.definir(None))

    def devolver(self, cert_id: int, n: int):
        """Botão 'Devolver': fecha o Chrome do 'Usar sessão' e devolve a sessão."""
        minha = self._minhas.get((cert_id, n))
        if not minha:
            return

        def trabalho():
            minha["chrome"].fechar()
            self._devolver_agora(cert_id, n)

        self.em_thread(trabalho, lambda _r, _e: (self.status(f"Sessão {n} do certificado {cert_id} devolvida."),
                                                 self.carregar(silencioso=True)))

    def _renovar_minhas(self):
        """Renova as reservas do 'Usar sessão' enquanto o app e o Chrome estão abertos."""
        def trabalho():
            for chave, minha in list(self._minhas.items()):
                try:
                    api.renovar(minha["token"], DURACAO_USO_S)
                except SessaoExpirada:
                    pass                               # o login venceu: renova de novo depois de entrar
                except Exception:
                    self._minhas.pop(chave, None)      # perdeu a reserva (liberada ou vencida)
        threading.Thread(target=trabalho, daemon=True).start()
        self.after(RENOVAR_USO_S * 1000, self._renovar_minhas)

    # ── Liberar (reserva de outra automação) ──────────────────────────────────

    def liberar(self, cert: dict, n: int, cliente: str | None):
        if not self.pode("liberar"):
            return
        if not messagebox.askyesno(
                "Liberar sessão",
                f"Liberar a sessão {n} de '{cert['nome']}'?\n\nEla está com '{cliente}'. A automação perde a "
                f"reserva. Use só se ela travou. A sessão é verificada antes de voltar a ser entregue."):
            return
        self.status(f"Liberando a sessão {n} de '{cert['nome']}'...")

        def fim(_res, erro):
            self.status(f"Erro ao liberar: {erro}" if erro else f"Sessão {n} de '{cert['nome']}' liberada: verificando.")
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.liberar(cert["id"], n), fim)

    def liberar_selecionada(self):
        sel = self._tab_reservas.selection()
        if not sel:
            return self.status("Selecione uma reserva na tabela.")
        cert_id, n = (int(x) for x in sel[0].split("|"))
        valores = self._tab_reservas.item(sel[0], "values")
        cert = {"id": cert_id, "nome": str(valores[0]).split(". ", 1)[-1]}
        if self.minha_reserva(cert_id, n):
            return self.devolver(cert_id, n)
        self.liberar(cert, n, valores[2])

    # ── Sessões Google (sem certificado) ──────────────────────────────────────

    def _exibir_google(self, dados, erro=None, silencioso: bool = False):
        if erro:
            if not isinstance(erro, SessaoExpirada):
                self.status(f"Erro ao falar com a API: {erro}")
            return
        self._google_dados = dados
        k = dados["contagem"]
        partes = [f"{k['livres']} livre(s)", f"{k['ocupadas']} ocupada(s)"]
        if k.get("verificando"):
            partes.append(f"{k['verificando']} verificando")
        if k.get("inativas"):
            partes.append(f"{k['inativas']} inativa(s)")
        if k.get("esperando"):
            partes.append(f"{k['esperando']} automação(ões) esperando")
        self._google_totais.configure(text=f"{k['total']} de {k['limite']} sessões: " + " · ".join(partes))
        tabela = self._tab_google
        vistos = []
        for i, s in enumerate(dados["sessoes"]):
            iid = str(s["sessao"])
            vistos.append(iid)
            status = "Verificando…" if s["verificando"] and s["status"] == "active" else \
                ROTULO_STATUS.get(s["status"], (s["status"], None))[0]
            if s["status"] == "busy" and s.get("reserva"):
                r = s["reserva"]
                situacao = f"em uso por {r.get('cliente')} · vence {formatar_hora(r.get('expira_em'))}"
            else:
                situacao = s.get("motivo") or s.get("ultimo_erro") or "—"
            valores = (s["sessao"], status, situacao, formatar_data(s.get("logged_in_at")),
                       s.get("capturada_por") or "—", formatar_data(s.get("last_check_at")), s.get("usos", 0))
            tags = ("ruim",) if s["status"] == "inactive" else ()
            if tabela.exists(iid):
                tabela.item(iid, values=valores, tags=tags)
                tabela.move(iid, "", i)
            else:
                tabela.insert("", i, iid=iid, values=valores, tags=tags)
        for iid in tabela.get_children():
            if iid not in vistos:
                tabela.delete(iid)
        if not silencioso:
            self.status(f"Atualizado {datetime.now():%H:%M:%S}")

    def _google_selecionada(self) -> dict | None:
        sel = self._tab_google.selection()
        if not sel:
            self.status("Selecione uma sessão Google na tabela.")
            return None
        n = int(sel[0])
        return next((s for s in (self._google_dados or {}).get("sessoes", []) if s["sessao"] == n), {"sessao": n})

    def _barra_google(self, texto: str, ativo: bool):
        self._google_info.configure(text=texto, text_color=("gray10", "gray90") if ativo else "gray55")
        self._b_google_capturar.configure(state="normal" if ativo else "disabled",
                                          fg_color=COR_ATIVA if ativo else COR_DESATIVADO)
        self._b_google_cancelar.configure(state="normal" if ativo else "disabled",
                                          fg_color="gray40" if ativo else COR_DESATIVADO)

    def criar_sessao_google(self, recriar: bool = False):
        """Abre um Chrome limpo na página do campo. recriar=True: a captura vai para a sessão selecionada."""
        if not self.pode("logar"):
            return
        if self._google:
            return self.status("Já tem uma criação de sessão Google em andamento: capture ou cancele antes.")
        alvo = None
        if recriar:
            sel = self._google_selecionada()
            if not sel:
                return
            if sel.get("status") == "busy":
                return self.status(f"A sessão Google {sel['sessao']} está ocupada: libere antes de recriar.")
            alvo = sel["sessao"]
        else:
            k = (self._google_dados or {}).get("contagem") or {}
            if k and k.get("total", 0) >= k.get("limite", 30):
                return messagebox.showwarning("Sessões Google", f"Já existem {k['total']} sessões Google (o limite). "
                                                                f"Apague uma antes de criar outra.")
        url = self._google_url.get().strip() or URL_GOOGLE_PADRAO
        if "://" not in url:
            url = "https://" + url
        chrome = self._google = ChromeGoogle(url)
        self._google_alvo = alvo
        o_que = f"recriando a sessão Google {alvo}" if alvo else "criando uma sessão Google nova"
        self.atividade.definir(o_que.capitalize())
        self._b_google_criar.configure(state="disabled")
        self._barra_google(f"Abrindo o Chrome ({o_que})...", False)
        self.status(f"Abrindo o Chrome limpo em {url}...")

        def aberto(_res, erro):
            if self._google is not chrome:
                return
            if erro:
                threading.Thread(target=chrome.fechar, daemon=True).start()
                return self._fim_google(f"Erro ao abrir o Chrome: {erro}")
            self._barra_google(f"Criação em andamento: {o_que} · {url}", True)
            self.status("Espere a página terminar de carregar e clique em 'Capturar sessão'. Não precisa logar.")
            threading.Thread(target=self._vigiar_google, args=(chrome,), daemon=True).start()
        self.em_thread(chrome.abrir, aberto)

    def _vigiar_google(self, chrome: ChromeGoogle):
        """Cancela a criação se o Chrome for fechado (ou ficar aberto tempo demais sem captura)."""
        fim, sem_chrome = time.time() + ESPERA_LOGIN_S, 0
        while time.time() < fim and self._google is chrome:
            time.sleep(2)
            if self._google_capturando:
                continue
            sem_chrome = sem_chrome + 1 if chrome.abas() is None else 0
            if sem_chrome >= 3 and self._google is chrome:
                return self.after(0, lambda: self._fim_google("Chrome fechado — criação da sessão Google cancelada."))
        if self._google is chrome:
            self.after(0, lambda: self._fim_google(f"Criação cancelada: {ESPERA_LOGIN_S // 60} min sem captura."))

    def capturar_sessao_google(self):
        chrome, alvo = self._google, self._google_alvo
        if not chrome or self._google_capturando:
            return
        self._google_capturando = True
        self._b_google_capturar.configure(state="disabled")
        self.status("Capturando a sessão do navegador e enviando para a API (a API abre a página para conferir)...")

        def trabalho():
            dados = chrome.capturar()
            return api.google_recriar(alvo, dados) if alvo else api.google_criar(dados)

        def fim(r, erro):
            self._google_capturando = False
            if self._google is not chrome:
                return
            if erro:
                self._b_google_capturar.configure(state="normal")
                msg = f"Não deu para salvar a sessão Google: {erro}"
                self.status(msg + " (o Chrome continua aberto: tente de novo ou cancele)")
                if not isinstance(erro, SessaoExpirada):
                    messagebox.showerror("Sessões Google", msg)
                return
            threading.Thread(target=chrome.fechar, daemon=True).start()
            if r["status"] == "active":
                self._fim_google(f"✓ Sessão Google {r['sessao']} {'recriada' if alvo else 'criada'}: ATIVA "
                                 f"({r.get('total_cookies')} cookie(s)).")
            else:
                self._fim_google(f"Sessão Google {r['sessao']} salva, mas a API não conseguiu abrir a página com ela: "
                                 f"{r.get('motivo')}")
            self.carregar(silencioso=True)
        self.em_thread(trabalho, fim)

    def cancelar_google(self):
        if self._google:
            self._fim_google("Criação da sessão Google cancelada.")

    def _fim_google(self, mensagem: str, avisar: bool = True):
        chrome, self._google, self._google_alvo = self._google, None, None
        if chrome:
            threading.Thread(target=chrome.fechar, daemon=True).start()
        self._barra_google("Nenhuma criação em andamento.", False)
        habilitar(self._b_google_criar, api.pode("logar"), COR_LOGAR)
        if "sessão google" in (self.atividade.fazendo or "").lower():
            self.atividade.definir(None)
        if avisar and mensagem:
            self.status(mensagem)

    def verificar_google(self):
        if not self.pode("verificar"):
            return
        s = self._google_selecionada()
        if not s:
            return
        n = s["sessao"]
        self.status(f"A API está abrindo a página com a sessão Google {n}...")

        def fim(r, erro):
            if erro:
                self.status(f"Erro ao verificar a sessão Google {n}: {erro}")
            else:
                self.status(f"Sessão Google {n}: " + ("ATIVA" if r["ativa"] else f"INATIVA — {r.get('motivo')}"))
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.google_verificar(n), fim)

    def verificar_google_todas(self):
        if not self.pode("verificar"):
            return
        self.status("A API está verificando todas as sessões Google (pode levar alguns minutos)...")

        def fim(r, erro):
            if erro:
                self.status(f"Erro ao verificar as sessões Google: {erro}")
            else:
                k = r["contagem"]
                self.status(f"Verificação concluída: {k['livres']} livre(s), {k['ocupadas']} ocupada(s), "
                            f"{k['inativas']} inativa(s).")
                self._exibir_google(r, silencioso=True)
        self.em_thread(api.google_verificar_todas, fim)

    def liberar_google(self):
        if not self.pode("liberar"):
            return
        s = self._google_selecionada()
        if not s:
            return
        n = s["sessao"]
        if s.get("status") != "busy":
            return self.status(f"A sessão Google {n} não está ocupada.")
        cliente = (s.get("reserva") or {}).get("cliente")
        if not messagebox.askyesno("Liberar sessão Google",
                                   f"Liberar a sessão Google {n}?\n\nEla está com '{cliente}'. A automação perde a "
                                   f"reserva. Use só se ela travou. A sessão é verificada antes de voltar."):
            return

        def fim(_r, erro):
            self.status(f"Erro ao liberar: {erro}" if erro else f"Sessão Google {n} liberada: verificando.")
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.google_liberar(n), fim)

    def apagar_google(self):
        if not self.pode("apagar"):
            return
        s = self._google_selecionada()
        if not s:
            return
        n = s["sessao"]
        if not messagebox.askyesno("Apagar sessão Google",
                                   f"Apagar a sessão Google {n}?\n\nAs automações deixam de recebê-la. "
                                   f"O número fica livre para a próxima sessão criada."):
            return

        def fim(_r, erro):
            self.status(f"Erro ao apagar: {erro}" if erro else f"Sessão Google {n} apagada.")
            self.carregar(silencioso=True)
        self.em_thread(lambda: api.google_apagar(n), fim)

    # ── Login automático ──────────────────────────────────────────────────────

    def _montar_auto(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Login automático", font=ctk.CTkFont(size=20, weight="bold")).pack(
            side="left", padx=(0, 16))
        self._auto_estado = ctk.CTkLabel(barra, text="● Parado", text_color=COR_NEUTRA,
                                         font=ctk.CTkFont(weight="bold"))
        self._auto_estado.pack(side="left", padx=(0, 12))
        self._b_auto_iniciar = ctk.CTkButton(barra, text="▶ Iniciar", width=110, fg_color=COR_ATIVA,
                                             hover_color="#24804a", command=self.iniciar_auto)
        self._b_auto_iniciar.pack(side="left")
        self._b_auto_parar = ctk.CTkButton(barra, text="■ Parar", width=100, fg_color=COR_DESATIVADO,
                                           hover_color="#922b21", state="disabled", command=self.parar_auto)
        self._b_auto_parar.pack(side="left", padx=6)
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self.carregar).pack(side="right")
        ctk.CTkLabel(aba, anchor="w", justify="left", wraplength=1050, text_color="gray60", text=(
            "Robô que fica rodando e loga sozinho as sessões de certificado inativas ou sem login, uma por vez. "
            "Para cada uma: reserva uma sessão Google, abre o Chrome com ela no portal da Receita, clica em "
            "'Entrar com gov.br' e em 'Seu certificado digital'. O certificado é escolhido sozinho (política "
            "AutoSelectCertificateForUrls do Chrome, ligada só durante o login). Depois envia a sessão para a API, "
            "como o 'Capturar sessão'. Precisa dos certificados instalados NESTA máquina."
        )).pack(fill="x")

        config = ctk.CTkFrame(aba)
        config.pack(fill="x", pady=(8, 4))
        linha = ctk.CTkFrame(config, fg_color="transparent")
        linha.pack(fill="x", padx=12, pady=(6, 2))
        ctk.CTkLabel(linha, text="Certificados:", font=ctk.CTkFont(weight="bold")).pack(side="left", anchor="n",
                                                                                        padx=(0, 8), pady=2)
        self._auto_certs = ctk.CTkFrame(linha, fg_color="transparent")
        self._auto_certs.pack(side="left", fill="x")
        ctk.CTkLabel(self._auto_certs, text="(carregando...)", text_color="gray55").grid(row=0, column=0)
        opcoes = ctk.CTkFrame(config, fg_color="transparent")
        opcoes.pack(fill="x", padx=12, pady=(2, 8))
        ctk.CTkLabel(opcoes, text="Esperar alguém resolver um hCaptcha por até").pack(side="left")
        self._auto_captcha = ctk.CTkEntry(opcoes, width=56)
        self._auto_captcha.insert(0, str(self._auto.espera_captcha_s))
        self._auto_captcha.pack(side="left", padx=4)
        ctk.CTkLabel(opcoes, text="s (0 = desiste na hora e tenta depois)").pack(side="left")
        ctk.CTkButton(opcoes, text="Certificados desta máquina", width=190, fg_color="gray40", hover_color="gray30",
                      command=self.certificados_maquina).pack(side="left", padx=(24, 6))
        self._b_auto_preparar = ctk.CTkButton(opcoes, text="Preparar esta máquina", width=170, fg_color="gray40",
                                              hover_color="gray30", command=self.preparar_maquina)
        self._b_auto_preparar.pack(side="left")

        self._auto_etapa = ctk.CTkLabel(aba, text="Parado.", anchor="w", justify="left", wraplength=1050,
                                        font=ctk.CTkFont(size=14, weight="bold"))
        self._auto_etapa.pack(fill="x", pady=(6, 0))
        self._auto_contagem = ctk.CTkLabel(aba, text="", anchor="w", text_color="gray60")
        self._auto_contagem.pack(fill="x")
        ctk.CTkLabel(aba, text="Sessões pendentes", anchor="w", font=ctk.CTkFont(size=15, weight="bold")).pack(
            fill="x", pady=(6, 0))
        self._tab_auto = self._tabela(aba, [
            ("certificado", "Certificado", 220), ("sessao", "Sessão", 70), ("status", "Status", 100),
            ("cliente", "Robô", 420)], altura=7)
        ctk.CTkLabel(aba, text="Log", anchor="w", font=ctk.CTkFont(size=15, weight="bold")).pack(fill="x", pady=(8, 0))
        self._auto_log = ctk.CTkTextbox(aba, height=180, wrap="word", font=ctk.CTkFont(family="Consolas", size=12))
        self._auto_log.pack(fill="both", expand=True, pady=(2, 0))
        self._auto_log.configure(state="disabled")

    def _botoes_auto(self):
        rodando = self._auto.rodando
        pode = api.pode("logar") and api.pode("usar")
        habilitar(self._b_auto_iniciar, pode and not rodando, COR_ATIVA)
        self._b_auto_parar.configure(state="normal" if rodando else "disabled",
                                     fg_color=COR_INATIVA if rodando else COR_DESATIVADO)
        self._auto_estado.configure(text="● Rodando" if rodando else "● Parado",
                                    text_color=COR_ATIVA if rodando else COR_NEUTRA)
        for caixa in self._auto_certs.winfo_children():
            if isinstance(caixa, ctk.CTkCheckBox):
                caixa.configure(state="disabled" if rodando else "normal")
        self._auto_captcha.configure(state="disabled" if rodando else "normal")

    def _exibir_auto(self, dados, erro=None, silencioso: bool = False):
        if erro:
            if not isinstance(erro, SessaoExpirada):
                self.status(f"Erro ao falar com a API: {erro}")
            return
        self._dados = dados
        certs = [b["certificado"] for b in dados["certificados"]]
        estrutura = [c["id"] for c in certs]
        if estrutura != self._auto_estrutura:            # monta as caixas dos certificados (todas marcadas)
            for w in self._auto_certs.winfo_children():
                w.destroy()
            anteriores = {cid: v.get() for cid, v in self._auto_checks.items()}
            self._auto_checks = {}
            for i, c in enumerate(certs):
                var = ctk.BooleanVar(value=anteriores.get(c["id"], True))
                ctk.CTkCheckBox(self._auto_certs, text=f"{c['id']}. {c['nome']}", variable=var, width=170).grid(
                    row=i // 5, column=i % 5, sticky="w", padx=4, pady=2)
                self._auto_checks[c["id"]] = var
            self._auto_estrutura = estrutura
            self._botoes_auto()
        tabela, vistos, i = self._tab_auto, [], 0
        escolhidos = self._auto.certificados
        for b in dados["certificados"]:
            c = b["certificado"]
            for s in b["sessoes"]:
                n = s["sessao"]
                if not pendente(s) and self._auto.alvo != (c["id"], n):
                    continue
                if self._auto.alvo == (c["id"], n):
                    robo = "▶ logando agora"
                elif not self._auto.rodando:
                    robo = "—"
                elif escolhidos is not None and c["id"] not in escolhidos:
                    robo = "fora da seleção"
                elif (espera := self._auto.espera(c["id"], n)):
                    robo = f"espera até {datetime.fromtimestamp(espera[0]):%H:%M}  ·  {espera[1][:140]}"
                else:
                    robo = "na fila"
                motivo = s.get("motivo") or ""
                if motivo and robo in ("—", "na fila"):
                    robo += f"  ·  {motivo[:120]}"
                iid = f"{c['id']}-{n}"
                vistos.append(iid)
                valores = (f"{c['id']}. {c['nome']}", n, ROTULO_STATUS.get(status_exibido(s), (s["status"],))[0], robo)
                if tabela.exists(iid):
                    tabela.item(iid, values=valores)
                    tabela.move(iid, "", i)
                else:
                    tabela.insert("", i, iid=iid, values=valores)
                i += 1
        for iid in tabela.get_children():
            if iid not in vistos:
                tabela.delete(iid)
        k = self._auto.contagem
        self._auto_contagem.configure(text=f"{i} sessão(ões) pendente(s)  ·  nesta execução: {k['sucessos']} logada(s), "
                                           f"{k['falhas']} falha(s)")
        if not silencioso:
            self.status(f"Atualizado {datetime.now():%H:%M:%S}")

    def _evento_auto(self, tipo: str, texto: str, extra: dict):
        """Vem da thread do robô: passa para a thread da tela."""
        try:
            self.after(0, lambda: self._evento_auto_tela(tipo, texto, extra))
        except (RuntimeError, TclError):
            pass                                          # app fechando

    def _evento_auto_tela(self, tipo: str, texto: str, extra: dict):
        if tipo == "log":
            self._log_auto(texto)
        elif tipo == "etapa":
            self._auto_etapa.configure(text=texto)
        elif tipo == "alvo":
            self.atividade.definir(f"Login automático: {texto}")
        elif tipo in ("sucesso", "falha"):
            self.atividade.definir("Login automático")
            if self._aba in (ABA_AUTO, ABA_SESSOES):
                self.after(800, lambda: self.carregar(silencioso=True))   # depois que o robô solta a sessão
        elif tipo == "fim":
            self._auto_etapa.configure(text=texto)
            if (self.atividade.fazendo or "").startswith("Login automático"):
                self.atividade.definir(None)
            self._botoes_auto()
            self.status(texto)
            if self._aba == ABA_AUTO:
                self.carregar(silencioso=True)

    def _log_auto(self, texto: str):
        caixa = self._auto_log
        caixa.configure(state="normal")
        caixa.insert("end", f"{datetime.now():%d/%m %H:%M:%S}  {texto}\n")
        linhas = int(caixa.index("end-1c").split(".")[0])
        if linhas > LOG_AUTO_LINHAS:
            caixa.delete("1.0", f"{linhas - LOG_AUTO_LINHAS}.0")
        caixa.see("end")
        caixa.configure(state="disabled")

    def iniciar_auto(self):
        if not self.pode("logar") or not self.pode("usar"):
            return
        if self._auto.rodando:
            return
        certs = {cid for cid, var in self._auto_checks.items() if var.get()}
        if not self._auto_checks:
            return self.status("Carregando os certificados... tente de novo em instantes.")
        if not certs:
            return self.status("Marque pelo menos um certificado para o login automático.")
        try:
            espera = max(0, min(600, int(self._auto_captcha.get().strip() or 0)))
        except ValueError:
            return self.status("O tempo de espera do hCaptcha precisa ser um número de segundos.")
        nomes = ", ".join(str(c) for c in sorted(certs))
        if not messagebox.askyesno("Login automático", (
                f"Iniciar o login automático para os certificados {nomes}?\n\n"
                "O robô loga, uma por vez, as sessões inativas ou sem login, usando as sessões Google como ponto de "
                "partida. Ele abre e fecha o Chrome nesta máquina: evite usar o login manual enquanto ele roda.\n\n"
                "Ele fica rodando até você clicar em 'Parar' (ou sair/fechar o app).")):
            return
        self._auto.espera_captcha_s = espera
        self._auto.iniciar(certs)
        self.atividade.definir("Login automático")
        self._botoes_auto()
        self.status("Login automático iniciado.")

    def parar_auto(self):
        if self._auto.rodando:
            self._auto.parar()
            self._auto_etapa.configure(text="Parando (fechando o Chrome do login em andamento)...")
            self.status("Parando o login automático...")

    def _parar_auto(self, esperar: bool = False):
        if self._auto.rodando:
            self._auto.parar()
            if esperar:
                self._auto.esperar_parar(15)

    def certificados_maquina(self):
        """Mostra qual certificado do Windows o robô vai usar para cada certificado cadastrado."""
        certs = [b["certificado"] for b in (self._dados or {}).get("certificados", [])]
        if not certs:
            return self.status("Carregando os certificados... tente de novo em instantes.")
        self.status("Lendo os certificados instalados no Windows...")

        def fim(lista, erro):
            if erro:
                return messagebox.showerror("Certificados desta máquina", str(erro))
            linhas = []
            for c in certs:
                try:
                    cw = escolher_certificado(c["cnpj"], lista)
                    linhas.append(f"✓ {c['id']}. {c['nome']}: {cw['cn']}\n      emissor {cw.get('emissor_cn')} · "
                                  f"vence {formatar_data(cw.get('validade'))}")
                except Exception as e:
                    linhas.append(f"✗ {c['id']}. {c['nome']}: {e}")
            self.status(f"{len(lista)} certificado(s) com chave privada no Windows.")
            messagebox.showinfo("Certificados desta máquina", "\n".join(linhas))
        self.em_thread(certificados_windows, fim)

    def preparar_maquina(self):
        """Uma vez por máquina: libera o usuário a gravar a política do Chrome (pede o administrador)."""
        if not messagebox.askyesno("Preparar esta máquina", (
                "O login automático grava, durante cada login, a política do Chrome que escolhe o certificado "
                "(AutoSelectCertificateForUrls, no registro do usuário). Em muitas máquinas o Windows deixa essa "
                "parte do registro só para leitura.\n\n"
                "Preparar cria a chave e dá permissão de escrita ao seu usuário. O Windows vai pedir o "
                "administrador (uma vez só). Continuar?")):
            return
        self.status("Preparando a máquina (confirme a janela do administrador)...")

        def fim(_r, erro):
            if erro:
                self.status(f"Preparação falhou: {erro}")
                return messagebox.showerror("Preparar esta máquina", str(erro))
            self.status("✓ Máquina preparada: o login automático já pode gravar a política do Chrome.")
            messagebox.showinfo("Preparar esta máquina", "Pronto. O login automático já pode escolher o certificado.")
        self.em_thread(PoliticaCertificado.preparar_maquina, fim)

    # ── Fechar ────────────────────────────────────────────────────────────────

    def _devolver_todas(self):
        for (cert_id, n), minha in list(self._minhas.items()):
            try:
                minha["chrome"].fechar()
            except Exception:
                pass
            self._devolver_agora(cert_id, n)

    def ao_fechar(self):
        """Devolve as sessões do 'Usar sessão', manda o tempo de tela e encerra a sessão antes de fechar."""
        if self._minhas:
            if not messagebox.askyesno("Fechar", f"Você está usando {len(self._minhas)} sessão(ões). "
                                                 f"Fechar o app devolve todas. Continuar?"):
                return
        if self._auto.rodando and not messagebox.askyesno("Fechar", "O login automático está rodando. "
                                                                    "Fechar o app para o robô. Continuar?"):
            return
            self._devolver_todas()
        if self._login:
            self._login.fechar()
        if self._google:
            self._google.fechar()
        self._parar_auto(esperar=True)
        if api.logado:
            self.atividade.fechar()
            self.atividade.enviar("saiu", sincrono=True)
            api.sair()
        self.destroy()


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()
