"""
receita_app.py
==============
App do time para as sessões da Receita Federal (página "Minhas Autorizações de Acesso").

O que faz:
  - Mostra os 9 certificados e se a sessão de cada um está ATIVA na API
    (botão "Verificar" pede para a API abrir a página agora e conferir).
  - LOGAR: abre um Chrome limpo na página de autorizações; você faz o login gov.br com o
    certificado e, com a página "Minhas Autorizações" aberta, clica em "Capturar sessão"
    (só ativo durante um login). O app envia cookies + storage para a API, que testa a
    sessão. "Logar inativos" faz isso em sequência para todos que não estão ativos.
  - USAR SESSÃO: abre um Chrome já logado com a sessão salva na API, direto na página de
    autorizações, para ver os CNPJs na mão (um Chrome por certificado).
  - ABA CNPJs: espelho de todos os CNPJs/CPFs das abas "Recebidas" de todos os certificados
    (+ os procurados e não encontrados), com busca por CNPJ ou nome. Atualiza a cada leitura.
  - ABA PROCURAR: cola vários CNPJs (ou importa .txt/.csv); cada um vira um job na fila da API
    (assíncrono) e o resultado aparece conforme fica pronto. "Forçar" relê os certificados.
  - ABA FILA: a fila de buscas da API em tempo real.

Configuração (formato .env), da menor para a maior prioridade:
    1. padrão:  API_URL=http://192.168.1.100:3068
    2. embutida no .exe: o desktop/.env usado no build (build_exe.bat)
    3. arquivo .env na mesma pasta do .exe (ou do .py)
    4. variáveis de ambiente API_URL / API_SECRET
Sem API_SECRET em nenhum lugar, o app pede na primeira vez e grava no .env ao lado do .exe.

Rodar:   python receita_app.py          (pip install -r requirements.txt)
Gerar:   build_exe.bat                  (Windows → entrega\receita_app.exe)
"""

import hashlib
import hmac
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlparse

import customtkinter as ctk
import requests
import websocket

from rpa_proc_ui import PaginaRpaProc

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


CHAVES_CONFIG = ("API_URL", "API_SECRET", "SECRET_LOGIN", "SECRET_LOGIN_SHA256", "ULTIMO_USUARIO")


def _carregar_config() -> dict:
    cfg = {"API_URL": API_URL_PADRAO, "API_SECRET": "", "SECRET_LOGIN": "", "SECRET_LOGIN_SHA256": "",
           "ULTIMO_USUARIO": ""}
    ambiente = {k: os.environ[k] for k in CHAVES_CONFIG if os.environ.get(k)}
    for fonte in (ler_env(ENV_EMBUTIDO), ler_env(ENV_LOCAL), ambiente):
        cfg.update({k.upper(): v for k, v in fonte.items() if k.upper() in cfg and v})   # secret_login = SECRET_LOGIN
    url = cfg["API_URL"].rstrip("/")
    if "://" not in url:
        url = "http://" + url          # aceita "192.168.1.100:3068"
    return {"api_url": url, "api_secret": cfg["API_SECRET"], "secret_login": cfg["SECRET_LOGIN"],
            "secret_login_sha256": cfg["SECRET_LOGIN_SHA256"].lower(), "ultimo_usuario": cfg["ULTIMO_USUARIO"]}


def login_configurado() -> bool:
    return bool(CONFIG["secret_login"] or CONFIG["secret_login_sha256"])


def secret_login_ok(valor: str) -> bool:
    """Confere o SECRET_LOGIN. No .exe vai só o hash (SHA-256), não o secret em texto."""
    valor = valor or ""
    if CONFIG["secret_login"]:
        return hmac.compare_digest(valor, CONFIG["secret_login"])
    if CONFIG["secret_login_sha256"]:
        return hmac.compare_digest(hashlib.sha256(valor.encode()).hexdigest(), CONFIG["secret_login_sha256"])
    return False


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
PORTA_USAR_BASE  = 9340            # Chrome do "Usar sessão": 9340 + id do certificado
PERFIS_DIR       = BASE_DIR / "_chrome_receita"
ABA_SESSOES, ABA_CNPJS, ABA_PROCURAR, ABA_FILA = "Sessões", "CNPJs", "Procurar", "Fila"
ABA_RPA = "RPA Proc"
INTERVALO_FILA_MS = 2000           # atualização da fila / das buscas em andamento
CLIENTE          = f"{os.getenv('USERNAME') or os.getenv('USER') or '?'}@{platform.node()}"
ESPERA_LOGIN_S   = 30 * 60         # tempo máximo de um login aberto sem captura
RE_CNPJ          = re.compile(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_NEUTRA  = "gray50"
COR_LOGAR   = "#1a6aad"
COR_DESATIVADO = ("gray70", "gray30")


def so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ── API ───────────────────────────────────────────────────────────────────────

class Api:
    def __init__(self, url: str, secret: str):
        self.url, self.secret = url, secret
        self.cliente = CLIENTE

    def _req(self, metodo: str, caminho: str, timeout: float = 30, **kw) -> dict:
        try:
            r = requests.request(metodo, f"{self.url}/api{caminho}", timeout=timeout,
                                 headers={"x-api-secret": self.secret}, **kw)
        except requests.ConnectionError:
            raise RuntimeError(f"sem conexão com a API em {self.url} — ela está no ar? "
                               f"O endereço/porta (API_URL) está certo?") from None
        except requests.Timeout:
            raise RuntimeError(f"a API em {self.url} demorou mais de {int(timeout)}s para responder") from None
        try:
            corpo = r.json()
        except ValueError:
            r.raise_for_status()
            raise RuntimeError(f"Resposta inesperada da API ({r.status_code})")
        if r.status_code >= 400:
            erro = corpo.get("error") or corpo.get("detail") or f"HTTP {r.status_code}"
            if isinstance(erro, list):   # validação do FastAPI
                erro = "; ".join(f"{'.'.join(map(str, e.get('loc', [])))}: {e.get('msg')}" for e in erro)
            raise RuntimeError(erro)
        return corpo

    def baixar(self, caminho: str, timeout: float = 30) -> bytes:
        """Arquivo cru da API (ex.: print de erro do RPA Proc)."""
        try:
            r = requests.get(f"{self.url}/api{caminho}", timeout=timeout, headers={"x-api-secret": self.secret})
        except requests.RequestException as e:
            raise RuntimeError(f"sem conexão com a API em {self.url}: {e}") from None
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code} ao baixar {caminho}")
        return r.content

    def sessions(self) -> list[dict]:
        return self._req("GET", "/sessions", timeout=10)["sessions"]

    def verificar(self, session_id: int) -> dict:
        return self._req("POST", f"/sessions/{session_id}/status", timeout=180)

    def verificar_todas(self) -> list[dict]:
        return self._req("POST", "/sessions/status", timeout=600)["sessions"]

    def enviar_login(self, session_id: int, dados: dict) -> dict:
        return self._req("POST", f"/sessions/{session_id}/cookies", json=dados, timeout=180)

    def credenciais(self, session_id: int) -> dict:
        return self._req("GET", f"/sessions/{session_id}/credenciais", timeout=15)

    def criar_jobs(self, documentos: list[str], forcar: bool) -> dict:
        return self._req("POST", "/cnpj/jobs", json={"cnpjs": documentos, "forcar": forcar, "cliente": self.cliente},
                         timeout=60)

    def jobs(self, ids: list[str] | None = None, limite: int = 500) -> dict:
        params = {"ids": ",".join(ids)} if ids else {"limite": limite}
        return self._req("GET", "/cnpj/jobs", params=params, timeout=15)

    def criar_leituras(self, session_ids: list[int]) -> dict:
        return self._req("POST", "/leituras", json={"sessoes": [str(i) for i in session_ids],
                                                     "cliente": self.cliente}, timeout=30)

    def health(self) -> dict:
        return self._req("GET", "/health", timeout=8)

    def limpar_jobs(self) -> dict:
        return self._req("DELETE", "/cnpj/jobs/concluidos", timeout=15)

    def espelho(self) -> list[dict]:
        return self._req("GET", "/cnpjs", timeout=60)["cnpjs"]


api = Api(CONFIG["api_url"], CONFIG["api_secret"])


# ── Chrome local ──────────────────────────────────────────────────────────────
#   ChromeLogin   porta 9333          o operador faz o login e clica em "Capturar sessão"
#   ChromeSessao  porta 9340 + id     "Usar sessão": abre a página já logada com a sessão da API

def encontrar_chrome() -> str:
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    raise RuntimeError("Google Chrome não encontrado. Instale o Chrome e tente de novo.")


def _cdp_http(porta: int, caminho: str, timeout: float = 2):
    return requests.get(f"http://127.0.0.1:{porta}{caminho}", timeout=timeout).json()


class CdpSessao:
    """Uma conexão CDP (websocket) com uma aba, para várias chamadas seguidas."""

    def __init__(self, ws_url: str, timeout: float = 15):
        self.ws  = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        self.seq = 0

    def chamar(self, metodo: str, params: dict | None = None) -> dict:
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": metodo, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.seq:      # eventos e respostas antigas são ignorados
                if "error" in msg:
                    raise RuntimeError(f"CDP {metodo}: {msg['error'].get('message')}")
                return msg.get("result", {})

    def avaliar(self, expressao: str):
        r = self.chamar("Runtime.evaluate", {"expression": expressao, "returnByValue": True})
        return r.get("result", {}).get("value")

    def fechar(self):
        try:
            self.ws.close()
        except Exception:
            pass


def cdp(ws_url: str, metodo: str, params: dict | None = None, timeout: float = 15) -> dict:
    """Uma chamada CDP avulsa numa aba do Chrome."""
    s = CdpSessao(ws_url, timeout)
    try:
        return s.chamar(metodo, params)
    finally:
        s.fechar()


def avaliar(ws_url: str, expressao: str):
    r = cdp(ws_url, "Runtime.evaluate", {"expression": expressao, "returnByValue": True})
    return r.get("result", {}).get("value")


def fechar_chrome_debug(porta: int):
    """Fecha o Chrome que estiver nesta porta de debug (o aberto antes pelo app)."""
    try:
        ws = _cdp_http(porta, "/json/version").get("webSocketDebuggerUrl")
        if ws:
            cdp(ws, "Browser.close", timeout=5)
            time.sleep(1.5)
    except Exception:
        pass


class ChromeLocal:
    """Chrome com perfil limpo e porta de debug própria."""

    def __init__(self, porta: int, perfil: Path, url_inicial: str, user_agent: str | None = None):
        self.porta, self.perfil, self.url_inicial = porta, perfil, url_inicial
        self.user_agent = user_agent
        self.processo   = None

    def abrir(self):
        fechar_chrome_debug(self.porta)
        if self.perfil.exists():
            shutil.rmtree(self.perfil, ignore_errors=True)
        extras = [f"--user-agent={self.user_agent}"] if self.user_agent else []
        self.processo = subprocess.Popen(
            [encontrar_chrome(), self.url_inicial,
             f"--remote-debugging-port={self.porta}", f"--user-data-dir={self.perfil}",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions",
             "--start-maximized", "--remote-allow-origins=*", *extras],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            if self.abas():
                return
            time.sleep(0.5)
        raise RuntimeError("O Chrome não respondeu na porta de debug.")

    def abas(self) -> list[dict] | None:
        """Abas abertas; None = Chrome fechado."""
        try:
            return [a for a in _cdp_http(self.porta, "/json") if a.get("type") == "page"]
        except Exception:
            return None

    def aba_receita(self) -> dict | None:
        for aba in self.abas() or []:
            if urlparse(aba.get("url", "")).hostname == HOST_RECEITA:
                return aba
        return None

    def fechar(self):
        fechar_chrome_debug(self.porta)
        if self.processo and self.processo.poll() is None:
            self.processo.terminate()


class ChromeLogin(ChromeLocal):
    """Chrome do login: o operador loga e clica em "Capturar sessão"."""

    def __init__(self, session_id: int):
        super().__init__(PORTA_CDP, PERFIS_DIR / f"session_{session_id}", URL_AUTORIZACOES)
        self.session_id = session_id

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
        """Cookies do navegador + storage da página + user agent + CNPJ logado."""
        aba = self.aba_receita()
        if not aba:
            raise RuntimeError(f"nenhuma aba do {HOST_RECEITA} aberta. Termine o login e abra a página "
                               f"'Minhas Autorizações de Acesso' antes de capturar.")
        ws = aba["webSocketDebuggerUrl"]
        cookies = cdp(ws, "Network.getAllCookies").get("cookies", [])
        cookies = [c for c in cookies if str(c.get("domain", "")).lstrip(".").endswith(DOMINIO_COOKIES)]
        if not cookies:
            raise RuntimeError("nenhum cookie do gov.br no navegador — o login foi concluído?")
        pagina = json.loads(avaliar(ws, """JSON.stringify({
            origin: location.origin, url: location.href, ua: navigator.userAgent,
            local: Object.assign({}, localStorage), sessao: Object.assign({}, sessionStorage),
            texto: document.body ? document.body.innerText : ''})"""))
        corte = pagina["texto"].find("Minhas Autoriza")
        cnpjs = RE_CNPJ.findall(pagina["texto"][:corte] if corte > 0 else "")
        return {
            "cookies":         [{k: c.get(k) for k in ("name", "value", "domain", "path", "expires",
                                                       "httpOnly", "secure", "sameSite")} for c in cookies],
            "origin":          pagina["origin"],
            "url":             pagina["url"],
            "user_agent":      pagina["ua"],
            "local_storage":   pagina["local"],
            "session_storage": pagina["sessao"],
            "titular_cnpj":    so_digitos(cnpjs[-1]) if cnpjs else None,
            "verificar":       True,
        }


def _script_storage(origin: str, local: dict, sessao: dict) -> str:
    """Roda antes do JS da página: devolve o localStorage/sessionStorage do login."""
    return (
        "(() => { const origem = %s, local = %s, sessao = %s;"
        " if (location.origin !== origem) return;"
        " for (const [k, v] of Object.entries(local)) localStorage.setItem(k, v);"
        " for (const [k, v] of Object.entries(sessao))"
        "   if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })();"
        % (json.dumps(origin), json.dumps(local), json.dumps(sessao))
    )


class ChromeSessao(ChromeLocal):
    """ "Usar sessão": Chrome separado (um por certificado) já logado com a sessão salva na API."""

    def __init__(self, session_id: int, user_agent: str | None):
        super().__init__(PORTA_USAR_BASE + session_id, PERFIS_DIR / f"usar_{session_id}", "about:blank",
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
            recusados = 0
            for c in cred.get("cookies") or []:
                param = {k: c[k] for k in ("name", "value", "domain", "path", "secure", "httpOnly") if k in c}
                if c.get("sameSite") in ("Strict", "Lax", "None"):
                    param["sameSite"] = c["sameSite"]
                if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0:
                    param["expires"] = c["expires"]
                try:
                    if not s.chamar("Network.setCookie", param).get("success", True):
                        recusados += 1
                except RuntimeError:
                    recusados += 1
            if cred.get("origin") and (cred.get("local_storage") or cred.get("session_storage")):
                s.chamar("Page.enable")   # sem isto o Chrome aceita o script mas não o executa
                s.chamar("Page.addScriptToEvaluateOnNewDocument", {"source": _script_storage(
                    cred["origin"], cred.get("local_storage") or {}, cred.get("session_storage") or {})})
            s.chamar("Page.navigate", {"url": cred.get("url") or URL_AUTORIZACOES})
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
    return texto.split(" ")[-1] if texto != "—" else ""


def _norm(t) -> str:
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    return " ".join(t.lower().split())


RE_DOCUMENTO = re.compile(r"\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}|\d{3}\.?\d{3}\.?\d{3}-?\d{2}")


def extrair_documentos(texto: str) -> list[str]:
    """CNPJs/CPFs (com ou sem pontuação) de um texto qualquer, sem repetir, na ordem."""
    vistos, docs = set(), []
    for m in RE_DOCUMENTO.findall(texto or ""):
        d = so_digitos(m)
        if len(d) in (11, 14) and d not in vistos:
            vistos.add(d)
            docs.append(d)
    return docs


def filtrar_espelho(linhas: list[dict], q: str) -> list[dict]:
    """Mesmo filtro da API (GET /api/cnpjs?q=): dígitos → CNPJ; texto → empresa ou certificado."""
    q = (q or "").strip()
    if not q:
        return linhas
    digitos, texto = so_digitos(q), _norm(q)
    if len(digitos) >= 3 and len(digitos) >= len(q.replace(" ", "")) * 0.6:
        return [e for e in linhas if digitos in e["digitos"]]
    return [e for e in linhas if texto in _norm(e.get("nome")) or
            any(texto in _norm(x["empresa"]) or texto in _norm(x["certificado"]["nome"]) for x in e["certificados"])]


def rotulo_job(j: dict) -> tuple[str, str]:
    """(texto do status, tag de cor) de um job da fila."""
    if j["status"] == "fila":
        return f"Na fila (#{j.get('posicao') or '?'})", "neutro"
    if j["status"] == "rodando":
        verbo = "Lendo" if j.get("tipo") == "leitura" else "Buscando"
        return f"{verbo}… {j.get('etapa') or ''}".strip(), "rodando"
    if j["status"] == "erro":
        return "Erro", "ruim"
    r = j.get("resultado") or {}
    if j.get("tipo") == "leitura":
        if r.get("ativa"):
            return f"✓ {r.get('total_recebidas', 0)} CNPJs lidos", "ok"
        return "✗ " + ("Sem login" if r.get("status_sessao") == "sem_login" else "Sessão inativa"), "ruim"
    if r.get("encontrado"):
        return "✓ Encontrado" + ("" if r.get("completo") else " (parcial)"), "ok"
    return "✗ Não encontrado" + ("" if r.get("completo") else " (parcial)"), "ruim"


ROTULO_STATUS = {"active": ("● Ativa", COR_ATIVA), "inactive": ("● Inativa", COR_INATIVA),
                 "sem_login": ("○ Sem login", COR_NEUTRA)}


# ── Interface ─────────────────────────────────────────────────────────────────

PAGINAS = [ABA_SESSOES, ABA_CNPJS, ABA_PROCURAR, ABA_FILA, ABA_RPA]
RECURSOS_NECESSARIOS = {"fila_cnpj", "espelho", "leituras", "rpa_proc", "logs", "rpa_proc_desfazer",
                        "rpa_proc_gravar_simulacao", "rpa_proc_consolidado", "rpa_proc_apenas_novos"}
VERSAO_APP = "2.9.0"              # sobe junto com a API (VERSAO em api/app/main.py)


def _versao(texto: str) -> tuple:
    """'2.9.0' → (2, 9, 0); texto estranho = (0,)."""
    try:
        return tuple(int(x) for x in str(texto).split("."))
    except ValueError:
        return (0,)


def saudacao(nome: str) -> str:
    h = datetime.now().hour
    return f"{'Bom dia' if h < 12 else 'Boa tarde' if h < 18 else 'Boa noite'}, {nome}!"


def centralizar(janela, pai, largura: int, altura: int):
    """Abre o diálogo no meio da janela do app."""
    pai.update_idletasks()
    x = pai.winfo_rootx() + max(0, (pai.winfo_width() - largura) // 2)
    y = pai.winfo_rooty() + max(0, (pai.winfo_height() - altura) // 3)
    janela.geometry(f"{largura}x{altura}+{x}+{y}")


class DialogEntrar(ctk.CTkToplevel):
    """Entrada do app: nome + SECRET_LOGIN. Pedido toda vez que o app abre."""

    def __init__(self, pai, nome_inicial: str = ""):
        super().__init__(pai)
        self.title("Entrar")
        centralizar(self, pai, 380, 290)
        self.resizable(False, False)
        self.transient(pai)
        self.resultado = None
        ctk.CTkLabel(self, text="Sessões da Receita Federal", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(18, 2))
        ctk.CTkLabel(self, text="Informe seu nome e o secret para usar o app.", text_color="gray60").pack()
        self._nome = ctk.CTkEntry(self, width=280, placeholder_text="Seu nome")
        self._nome.pack(pady=(16, 6))
        if nome_inicial:
            self._nome.insert(0, nome_inicial)
        self._secret = ctk.CTkEntry(self, width=280, placeholder_text="Secret", show="•")
        self._secret.pack(pady=6)
        self._erro = ctk.CTkLabel(self, text="", text_color=COR_INATIVA)
        self._erro.pack()
        ctk.CTkButton(self, text="Entrar", width=280, command=self._entrar).pack(pady=(4, 12))
        for campo in (self._nome, self._secret):
            campo.bind("<Return>", lambda _e: self._entrar())
        self.after(100, lambda: (self.grab_set(), (self._secret if nome_inicial else self._nome).focus_set()))

    def _entrar(self):
        nome = " ".join(self._nome.get().split())
        if not nome:
            self._erro.configure(text="Digite seu nome.")
            return
        if not login_configurado():
            self._erro.configure(text="SECRET_LOGIN não configurado no .env do app.")
            return
        if not secret_login_ok(self._secret.get()):
            self._secret.delete(0, "end")
            self._erro.configure(text="Secret incorreto.")
            return
        self.resultado = nome
        self.grab_release()
        self.destroy()


class DialogLeitura(ctk.CTkToplevel):
    """'Buscar todos os CNPJs': escolhe os certificados cuja aba Recebidas será lida inteira."""

    def __init__(self, pai, sessions: list[dict]):
        super().__init__(pai)
        self.title("Buscar todos os CNPJs")
        centralizar(self, pai, 460, 520)
        self.transient(pai)
        self.resultado = None
        ctk.CTkLabel(self, text="Buscar todos os CNPJs", font=ctk.CTkFont(size=16, weight="bold")).pack(pady=(16, 2))
        ctk.CTkLabel(self, wraplength=410, justify="left", text_color="gray60", text=(
            "A API entra em cada certificado marcado e lê a aba Recebidas inteira (todos os CNPJs/CPFs, "
            "validade e situação). O resultado vai para a aba CNPJs. Cada certificado vira um job na Fila.")).pack(padx=20)
        self._todas = ctk.CTkCheckBox(self, text="Buscar de todas as sessões", command=self._ao_marcar_todas,
                                      font=ctk.CTkFont(weight="bold"))
        self._todas.pack(anchor="w", padx=24, pady=(14, 6))
        lista = ctk.CTkScrollableFrame(self, height=250)
        lista.pack(fill="both", expand=True, padx=20)
        self._caixas = []
        for s in sessions:
            cert = s["certificado"]
            tem_login = s["status"] != "sem_login"
            rotulo = f"{cert['id']}. {cert['nome']}  —  " + (
                "ativa" if s["ativa"] else "inativa" if tem_login else "sem login")
            caixa = ctk.CTkCheckBox(lista, text=rotulo)
            caixa.pack(anchor="w", pady=3)
            self._caixas.append((cert, caixa, tem_login))
        self._erro = ctk.CTkLabel(self, text="", text_color=COR_INATIVA)
        self._erro.pack()
        botoes = ctk.CTkFrame(self, fg_color="transparent")
        botoes.pack(pady=(4, 14))
        ctk.CTkButton(botoes, text="Buscar", width=150, fg_color=COR_ATIVA, hover_color="#24804a",
                      command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(botoes, text="Cancelar", width=110, fg_color="gray40", hover_color="gray30",
                      command=self.destroy).pack(side="left", padx=6)
        self._todas.select()
        self._ao_marcar_todas()
        self.after(100, self.grab_set)

    def _ao_marcar_todas(self):
        todas = bool(self._todas.get())
        for _cert, caixa, tem_login in self._caixas:
            if todas:
                caixa.select() if tem_login else caixa.deselect()
                caixa.configure(state="disabled")
            else:
                caixa.configure(state="normal" if tem_login else "disabled")

    def _ok(self):
        ids = [cert["id"] for cert, caixa, _ in self._caixas if caixa.get()]
        if not ids:
            self._erro.configure(text="Marque pelo menos um certificado com login.")
            return
        self.resultado = ids
        self.destroy()


class App(PaginaRpaProc, ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Receita — Sessões e CNPJs  ·  API {CONFIG['api_url']}")
        self.geometry("1280x780")
        self.minsize(1000, 600)
        self._ocupado    = False
        self._login      = None          # ChromeLogin em andamento
        self._login_cert = None
        self._capturando = False
        self._fila       = []            # certificados esperando login ("Logar inativos")
        self._sessions   = []
        self._espelho    = []            # GET /api/cnpjs
        self._espelho_ts = 0.0
        self._espelho_sujo = True
        self._minhas     = {}            # job_id → job pedido por este app (buscas e leituras)
        self._consultando_fila = False
        self._filtro_after = None
        self._usuario    = None          # nome de quem entrou (None = app bloqueado)
        self.api         = api
        self._aba        = ABA_SESSOES

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(1, weight=1)

        # ── Topo: saudação + Secret ──
        topo = ctk.CTkFrame(self, height=58, corner_radius=0)
        topo.grid(row=0, column=0, columnspan=2, sticky="ew")
        self._saudacao = ctk.CTkLabel(topo, text="🔒 Entre com o secret para usar o app",
                                      font=ctk.CTkFont(size=18, weight="bold"))
        self._saudacao.pack(side="left", padx=20, pady=12)
        ctk.CTkButton(topo, text="🔑 Secret", width=110, fg_color="gray40", hover_color="gray30",
                      command=self.entrar).pack(side="right", padx=16)

        # ── Painel lateral ──
        lateral = ctk.CTkFrame(self, width=210, corner_radius=0)
        lateral.grid(row=1, column=0, sticky="ns")
        lateral.grid_propagate(False)
        ctk.CTkLabel(lateral, text="Receita Federal", font=ctk.CTkFont(size=16, weight="bold")).pack(
            anchor="w", padx=18, pady=(18, 0))
        ctk.CTkLabel(lateral, text="Sessões e CNPJs", text_color="gray60").pack(anchor="w", padx=18, pady=(0, 14))
        self._nav = {}
        for nome in PAGINAS:
            b = ctk.CTkButton(lateral, text=nome, anchor="w", height=38, corner_radius=8,
                              font=ctk.CTkFont(size=14), fg_color="transparent",
                              text_color=("gray10", "gray90"), hover_color=("gray75", "gray25"),
                              command=lambda n=nome: self.mostrar(n))
            b.pack(fill="x", padx=10, pady=2)
            self._nav[nome] = b
        self._api_info = ctk.CTkLabel(lateral, text=f"App {VERSAO_APP}\nAPI {CONFIG['api_url']}", justify="left",
                                      text_color="gray55", font=ctk.CTkFont(size=11), wraplength=180)
        self._api_info.pack(side="bottom", anchor="w", padx=18, pady=14)

        # ── Conteúdo: as páginas ficam empilhadas na mesma célula ──
        conteudo = ctk.CTkFrame(self, fg_color="transparent")
        conteudo.grid(row=1, column=1, sticky="nsew", padx=16, pady=(12, 0))
        conteudo.grid_rowconfigure(0, weight=1)
        conteudo.grid_columnconfigure(0, weight=1)
        self._estilo_tabelas()
        self._paginas = {}
        for nome, montar in ((ABA_SESSOES, self._montar_aba_sessoes), (ABA_CNPJS, self._montar_aba_cnpjs),
                             (ABA_PROCURAR, self._montar_aba_procurar), (ABA_FILA, self._montar_aba_fila),
                             (ABA_RPA, self._montar_aba_rpa)):
            pagina = ctk.CTkFrame(conteudo, fg_color="transparent")
            pagina.grid(row=0, column=0, sticky="nsew")
            montar(pagina)
            self._paginas[nome] = pagina

        # Cobertura do app bloqueado (sem secret): navega pelas páginas, mas não vê nada
        self._bloqueio = ctk.CTkFrame(conteudo, corner_radius=12)
        self._bloqueio.grid(row=0, column=0, sticky="nsew")
        caixa = ctk.CTkFrame(self._bloqueio, fg_color="transparent")
        caixa.place(relx=0.5, rely=0.45, anchor="center")
        ctk.CTkLabel(caixa, text="🔒", font=ctk.CTkFont(size=48)).pack()
        ctk.CTkLabel(caixa, text="Conteúdo bloqueado", font=ctk.CTkFont(size=20, weight="bold")).pack(pady=(4, 2))
        ctk.CTkLabel(caixa, text="Clique em 'Secret', no canto superior direito, e entre com seu nome e o secret.",
                     text_color="gray60").pack()
        ctk.CTkButton(caixa, text="Entrar", width=160, command=self.entrar).pack(pady=14)

        self._status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=1200)
        self._status.grid(row=2, column=0, columnspan=2, sticky="ew", padx=18, pady=(4, 8))

        self.mostrar(ABA_SESSOES)
        self.after(INTERVALO_FILA_MS, self._tick_fila)
        self.after(INTERVALO_FILA_MS, self._rpa_tick)
        self.after(400, self.entrar)

    # ── Entrada (secret de login) ────────────────────────────────────────────

    @property
    def bloqueado(self) -> bool:
        return self._usuario is None

    def entrar(self):
        """Pede nome + secret. Com o app liberado, serve para trocar de usuário."""
        anterior = self._usuario
        dialogo = DialogEntrar(self, self._usuario or CONFIG.get("ultimo_usuario", ""))
        self.wait_window(dialogo)
        if not dialogo.resultado:
            if anterior is None:
                self.status("App bloqueado: clique em 'Secret' e entre com seu nome e o secret.")
            return
        self._usuario = dialogo.resultado
        api.cliente = f"{self._usuario} ({platform.node()})"
        try:
            salvar_env_local("ULTIMO_USUARIO", self._usuario)
        except OSError:
            pass
        self._saudacao.configure(text=saudacao(self._usuario))
        self._bloqueio.grid_remove()
        self.mostrar(self._aba)
        if anterior is None:
            self._conferir_api()
            self.carregar()

    def _conferir_api(self):
        """Compara a versão do app com a da API e avisa quem estiver desatualizado:
        API antiga (falta recurso que este app usa)  → atualizar a VM
        app antigo (API com versão maior que o app)  → gerar o .exe de novo / git pull na máquina"""
        def fim(res, erro):
            base = f"App {VERSAO_APP}\nAPI {CONFIG['api_url']}"
            if erro:
                self._api_info.configure(text=f"{base}\n✗ API fora do ar", text_color=COR_INATIVA)
                return
            versao_api = res.get("versao") or "?"
            faltando = RECURSOS_NECESSARIOS - set(res.get("recursos") or [])
            if faltando or _versao(versao_api) < _versao(VERSAO_APP):
                self._api_info.configure(text=f"{base}\n⚠ API desatualizada ({versao_api})", text_color="#d68910")
                messagebox.showwarning("API desatualizada", (
                    f"A API em {CONFIG['api_url']} está na versão {versao_api}, mais antiga que este app ({VERSAO_APP})."
                    + (f"\nFalta na API: {', '.join(sorted(faltando))}." if faltando else "")
                    + "\n\nNa VM, na pasta do projeto, rode:\n    git pull origin portal-receita\n"
                      "    docker compose up -d --build"))
            elif _versao(versao_api) > _versao(VERSAO_APP):
                self._api_info.configure(text=f"{base}\n⚠ APP desatualizado (API {versao_api})", text_color="#d68910")
                messagebox.showwarning("App desatualizado", (
                    f"Este app está na versão {VERSAO_APP}, mas a API já está na {versao_api}.\n"
                    "Telas e opções novas (ex.: checkboxes do RPA Proc) não aparecem neste app.\n\n"
                    "Use o .exe novo (gerado com o build_exe.bat a partir da branch portal-receita) ou, rodando pelo "
                    "Python, faça:\n    git pull origin portal-receita"))
            else:
                self._api_info.configure(text=f"{base}\n✓ versão {versao_api}", text_color=COR_ATIVA)
        self.em_thread(api.health, fim)

    # ── Navegação (painel lateral) ───────────────────────────────────────────

    def mostrar(self, nome: str):
        self._aba = nome
        self._paginas[nome].tkraise()
        for n, b in self._nav.items():
            b.configure(fg_color=COR_LOGAR if n == nome else "transparent",
                        text_color="white" if n == nome else ("gray10", "gray90"))
        if self.bloqueado:
            self._bloqueio.tkraise()
            return
        if nome == ABA_CNPJS and (self._espelho_sujo or time.time() - self._espelho_ts > 60):
            self.carregar_espelho()
        elif nome == ABA_RPA:
            self._rpa_ao_entrar()
        elif nome in (ABA_FILA, ABA_PROCURAR):
            self._tick_fila(agendar=False)

    # ── Abas: montagem ────────────────────────────────────────────────────────

    def _montar_aba_sessoes(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Sessões", font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=(0, 16))
        ctk.CTkButton(barra, text="Logar inativos", width=120, fg_color=COR_LOGAR,
                      command=self.logar_inativos).pack(side="left")
        ctk.CTkButton(barra, text="Verificar todas", width=120, command=self.verificar_todas).pack(side="left", padx=6)
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self.carregar).pack(side="left")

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

    def _montar_aba_cnpjs(self, aba):
        titulo = ctk.CTkFrame(aba, fg_color="transparent")
        titulo.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(titulo, text="CNPJs", font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=(0, 16))
        ctk.CTkButton(titulo, text="Buscar todos os CNPJs...", width=190, fg_color=COR_ATIVA, hover_color="#24804a",
                      command=self.buscar_todos).pack(side="right")
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        self._busca = ctk.CTkEntry(barra, width=360,
                                   placeholder_text="Buscar por CNPJ/CPF ou nome (empresa ou certificado)")
        self._busca.pack(side="left")
        self._busca.bind("<KeyRelease>", lambda _e: self._agendar_filtro())
        ctk.CTkButton(barra, text="↻ Atualizar", width=100,
                      command=lambda: self.carregar_espelho(forcar=True)).pack(side="left", padx=6)
        ctk.CTkButton(barra, text="Procurar de novo (forçado) os selecionados", width=280, fg_color=COR_LOGAR,
                      command=self.reprocurar_selecionados).pack(side="right")
        self._espelho_info = ctk.CTkLabel(aba, text="", anchor="w", text_color="gray60")
        self._espelho_info.pack(fill="x")
        self._tab_cnpjs = self._tabela(aba, [
            ("documento", "CNPJ / CPF", 150), ("empresa", "Empresa", 330), ("certificado", "Certificado", 170),
            ("validade", "Validade", 90), ("situacao", "Situação", 90), ("lido", "Lido do certificado", 150),
            ("consultado", "Última busca", 130)])

    def _montar_aba_procurar(self, aba):
        ctk.CTkLabel(aba, text="Procurar CNPJs", anchor="w", font=ctk.CTkFont(size=20, weight="bold")).pack(fill="x")
        ctk.CTkLabel(aba, anchor="w", justify="left", wraplength=1050, text=(
            "Cole um ou mais CNPJs/CPFs (um por linha, ou separados por vírgula/espaço) ou importe um arquivo. "
            "Cada um vira um job na fila; o resultado aparece aqui embaixo assim que fica pronto "
            "e a aba CNPJs é atualizada.")).pack(fill="x")
        self._texto_busca = ctk.CTkTextbox(aba, height=90)
        self._texto_busca.pack(fill="x", pady=6)
        self._texto_busca.bind("<KeyRelease>", lambda _e: self._contar_documentos())
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkButton(barra, text="Importar arquivo...", width=140, fg_color="gray40", hover_color="gray30",
                      command=self.importar_arquivo).pack(side="left")
        self._forcar = ctk.CTkCheckBox(barra, text="Forçar: ler os certificados de novo agora "
                                                   "(não usa o que já está na aba CNPJs)")
        self._forcar.select()
        self._forcar.pack(side="left", padx=12)
        ctk.CTkButton(barra, text="Limpar lista", width=100, fg_color="gray40", hover_color="gray30",
                      command=self.limpar_minhas).pack(side="right")
        self._btn_enfileirar = ctk.CTkButton(barra, text="Colocar na fila", width=140, fg_color=COR_ATIVA,
                                             hover_color="#24804a", command=self.enfileirar)
        self._btn_enfileirar.pack(side="right", padx=6)
        self._docs_info = ctk.CTkLabel(aba, text="Nenhum documento reconhecido.", anchor="w", text_color="gray60")
        self._docs_info.pack(fill="x", pady=(4, 0))
        self._tab_minhas = self._tabela(aba, [
            ("documento", "CNPJ / CPF", 150), ("status", "Status", 210), ("certificado", "Certificado", 170),
            ("empresa", "Empresa", 300), ("validade", "Validade", 90), ("situacao", "Situação", 90),
            ("quando", "Concluído", 110)])

    def _montar_aba_fila(self, aba):
        barra = ctk.CTkFrame(aba, fg_color="transparent")
        barra.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(barra, text="Fila", font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=(0, 16))
        self._fila_info = ctk.CTkLabel(barra, text="Fila: —", anchor="w", font=ctk.CTkFont(weight="bold"))
        self._fila_info.pack(side="left")
        ctk.CTkButton(barra, text="Limpar concluídos", width=140, fg_color="gray40", hover_color="gray30",
                      command=self.limpar_concluidos).pack(side="right")
        self._tab_fila = self._tabela(aba, [
            ("pos", "#", 45), ("documento", "CNPJ / CPF ou certificado", 230), ("status", "Status", 210),
            ("forcado", "Forçado", 70), ("cliente", "Pedido por", 140), ("criado", "Pedido em", 90),
            ("duracao", "Duração", 70), ("resultado", "Resultado", 420)])

    # ── Tabelas (ttk.Treeview: aguenta milhares de linhas) ───────────────────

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
        self._cores_tag = {"ok": "#2e9e5b" if escuro else "#1e7a44", "ruim": "#e05a4a" if escuro else "#b03020",
                           "neutro": "gray60", "rodando": "#4aa3e0" if escuro else "#1a6aad",
                           "acao": "#b07cff" if escuro else "#6a2fb0", "simulacao": "#4aa3e0" if escuro else "#1a6aad",
                           "aviso": "#e6a23c" if escuro else "#a8650a"}

    def _tabela(self, pai, colunas: list[tuple]) -> ttk.Treeview:
        quadro = ctk.CTkFrame(pai, fg_color="transparent")
        quadro.pack(fill="both", expand=True, pady=(6, 0))
        tabela = ttk.Treeview(quadro, columns=[c[0] for c in colunas], show="headings", selectmode="extended")
        for chave, titulo, largura in colunas:
            tabela.heading(chave, text=titulo, anchor="w")
            tabela.column(chave, width=largura, minwidth=40, anchor="w", stretch=chave in ("empresa", "resultado", "mensagem", "nome"))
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
            self.after(0, lambda: ao_terminar(res, err))
        threading.Thread(target=rodar, daemon=True).start()

    def _ocupar(self) -> bool:
        if self._ocupado:
            self.status("Aguarde a operação atual terminar.")
            return False
        self._ocupado = True
        return True

    # ── Lista ─────────────────────────────────────────────────────────────────

    def carregar(self):
        if self.bloqueado:
            return
        self.status(f"Buscando sessões em {CONFIG['api_url']}...")
        self.em_thread(api.sessions, self._exibir)

    def _exibir(self, sessions, erro=None):
        for w in self._lista.winfo_children():
            w.destroy()
        if erro:
            self.status(f"Erro ao falar com a API: {erro}")
            ctk.CTkLabel(self._lista, text=f"Não foi possível falar com a API.\n\n{erro}",
                         text_color=COR_INATIVA, wraplength=820, justify="center").pack(pady=20)
            if "secret" in str(erro).lower():
                self.status(f"A API recusou o API_SECRET ({erro}). Confira o API_SECRET no .env do app "
                            f"(é o mesmo do .env da API, diferente do secret de entrada).")
            return
        self._sessions = sessions
        ativas = sum(1 for s in sessions if s["ativa"])
        self.status(f"{ativas}/{len(sessions)} sessões ativas · atualizado {datetime.now():%H:%M:%S}")
        for s in sessions:
            self._card(s)

    def _card(self, s: dict):
        cert = s["certificado"]
        rotulo, cor = ROTULO_STATUS.get(s["status"], (s["status"], COR_NEUTRA))
        card = ctk.CTkFrame(self._lista)
        card.pack(fill="x", padx=4, pady=4)
        card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(card, text=rotulo, text_color=cor, width=100,
                     font=ctk.CTkFont(weight="bold")).grid(row=0, column=0, padx=(12, 4), pady=(10, 2), sticky="w")
        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, padx=4, pady=(10, 2), sticky="w")
        ctk.CTkLabel(info, text=f"{cert['id']}. {cert['nome']}", font=ctk.CTkFont(weight="bold")).pack(anchor="w")
        ctk.CTkLabel(info, text=f"{cert['razao_social']} · {cert['cnpj']}", text_color="gray60",
                     font=ctk.CTkFont(size=11)).pack(anchor="w")

        datas = ctk.CTkFrame(card, fg_color="transparent")
        datas.grid(row=0, column=2, padx=8, pady=(10, 2), sticky="e")
        for texto in (f"Login: {formatar_data(s.get('logged_in_at'))}",
                      f"Verificada: {formatar_data(s.get('last_check_at'))}",
                      f"CNPJs recebidos: {s.get('total_recebidas') or 0}"):
            ctk.CTkLabel(datas, text=texto, text_color="gray60", font=ctk.CTkFont(size=11)).pack(anchor="e")

        botoes = ctk.CTkFrame(card, fg_color="transparent")
        botoes.grid(row=0, column=3, padx=(4, 12), pady=10)
        ctk.CTkButton(botoes, text="Logar", width=90, fg_color=COR_LOGAR,
                      command=lambda c=cert: self.logar(c)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(botoes, text="Verificar", width=90, state="normal" if s["status"] != "sem_login" else "disabled",
                      command=lambda c=cert: self.verificar(c)).pack(side="left", padx=(0, 6))
        ctk.CTkButton(botoes, text="Usar sessão", width=100, hover_color="#24804a",
                      fg_color=COR_ATIVA if s["ativa"] else COR_DESATIVADO,
                      state="normal" if s["ativa"] else "disabled",
                      command=lambda c=cert: self.usar_sessao(c)).pack(side="left")

        detalhe = s.get("motivo") if not s["ativa"] else None
        if detalhe:
            cor_detalhe = COR_NEUTRA if s["status"] == "sem_login" else COR_INATIVA
            ctk.CTkLabel(card, text=detalhe, text_color=cor_detalhe, font=ctk.CTkFont(size=11),
                         wraplength=800, justify="left").grid(row=1, column=0, columnspan=4, padx=12,
                                                              pady=(0, 6), sticky="w")

    # ── Verificar ─────────────────────────────────────────────────────────────

    def verificar(self, cert: dict):
        if not self._ocupar():
            return
        self.status(f"A API está abrindo a página com a sessão de '{cert['nome']}'...")

        def fim(res, erro):
            self._ocupado = False
            if erro:
                self.status(f"Erro ao verificar '{cert['nome']}': {erro}")
            else:
                self.status(f"'{cert['nome']}': {'ATIVA' if res['ativa'] else 'INATIVA'}"
                            + (f" — {res['total_recebidas']} CNPJs em Recebidas" if res["ativa"]
                               else f" — {res.get('motivo')}"))
            self.after(300, self.carregar)
        self.em_thread(lambda: api.verificar(cert["id"]), fim)

    def verificar_todas(self):
        if not self._ocupar():
            return
        self.status("A API está verificando todas as sessões (pode levar um minuto)...")

        def fim(res, erro):
            self._ocupado = False
            self._exibir(res, erro)
        self.em_thread(api.verificar_todas, fim)

    # ── Aba CNPJs (espelho) ──────────────────────────────────────────────────

    def carregar_espelho(self, forcar: bool = False):
        if self.bloqueado:
            return
        self._espelho_info.configure(text="Carregando o espelho da API...")

        def fim(res, erro):
            if erro:
                self._espelho_info.configure(text=f"Erro ao carregar os CNPJs: {erro}")
                return
            self._espelho, self._espelho_ts, self._espelho_sujo = res, time.time(), False
            self._aplicar_filtro()
        self.em_thread(api.espelho, fim)

    def _agendar_filtro(self):
        if self._filtro_after:
            self.after_cancel(self._filtro_after)
        self._filtro_after = self.after(250, self._aplicar_filtro)

    def _aplicar_filtro(self):
        self._filtro_after = None
        linhas = filtrar_espelho(self._espelho, self._busca.get())
        t = self._tab_cnpjs
        t.delete(*t.get_children())
        for e in linhas:
            consultado = formatar_data(e.get("consultado_em"))
            if not e["certificados"]:
                aviso = " (sessões inativas na busca)" if e.get("sessoes_inativas") else ""
                t.insert("", "end", iid=f"{e['digitos']}|0", tags=("ruim",), values=(
                    e["documento"], e.get("nome") or "—", "não encontrado" + aviso, "", "", "", consultado))
                continue
            for x in e["certificados"]:
                cert = x["certificado"]["nome"] + ("" if x["sessao_ativa"] else " (sessão inativa)")
                tag = "ok" if (x["situacao"] or "").lower() == "ativa" and x["sessao_ativa"] else "neutro"
                t.insert("", "end", iid=f"{e['digitos']}|{x['certificado']['id']}", tags=(tag,), values=(
                    e["documento"], x["empresa"] or "—", cert, x["validade"] or "", x["situacao"] or "",
                    formatar_data(x.get("lido_em")), consultado))
        achados = sum(1 for e in self._espelho if e["encontrado"])
        filtro = self._busca.get().strip()
        self._espelho_info.configure(text=(
            f"{len(linhas)} de {len(self._espelho)} documentos" if filtro else
            f"{len(self._espelho)} documentos · {achados} em algum certificado") +
            f" · espelho de {datetime.now():%H:%M:%S}. As listas são relidas a cada verificação/busca.")

    def buscar_todos(self):
        """Modal: escolhe os certificados e põe na fila a leitura completa da aba Recebidas de cada um."""
        if not self._sessions:
            self.status("Carregando as sessões... tente de novo em instantes.")
            self.carregar()
            return
        dialogo = DialogLeitura(self, self._sessions)
        self.wait_window(dialogo)
        if not dialogo.resultado:
            return
        ids = dialogo.resultado
        self.status(f"Colocando a leitura de {len(ids)} certificado(s) na fila...")

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao pedir a leitura: {erro}")
                return messagebox.showerror("Buscar todos os CNPJs", str(erro))
            for j in res["criados"] + res["reaproveitados"]:
                self._minhas[j["id"]] = j
            self.status(f"{len(res['criados'])} leitura(s) de certificado na fila"
                        + (f", {len(res['reaproveitados'])} já estavam" if res["reaproveitados"] else "")
                        + ". Acompanhe na Fila; a aba CNPJs atualiza sozinha quando terminar.")
            self.mostrar(ABA_FILA)
        self.em_thread(lambda: api.criar_leituras(ids), fim)

    def reprocurar_selecionados(self):
        docs = sorted({iid.split("|")[0] for iid in self._tab_cnpjs.selection()})
        if not docs:
            self.status("Selecione uma ou mais linhas na aba CNPJs (Ctrl/Shift + clique).")
            return
        self._enviar_jobs(docs, forcar=True)

    # ── Aba Procurar ─────────────────────────────────────────────────────────

    def _contar_documentos(self):
        docs = extrair_documentos(self._texto_busca.get("1.0", "end"))
        self._docs_info.configure(text=f"{len(docs)} documento(s) reconhecido(s)." if docs
                                  else "Nenhum documento reconhecido.")
        return docs

    def importar_arquivo(self):
        caminho = filedialog.askopenfilename(title="Arquivo com CNPJs/CPFs",
                                             filetypes=[("Texto/CSV", "*.txt *.csv"), ("Todos", "*.*")])
        if not caminho:
            return
        try:
            texto = Path(caminho).read_text(encoding="utf-8-sig", errors="replace")
        except OSError as e:
            return messagebox.showerror("Importar", str(e))
        self._texto_busca.insert("end", "\n" + texto)
        self._contar_documentos()

    def enfileirar(self):
        docs = self._contar_documentos()
        if not docs:
            self.status("Nenhum CNPJ/CPF reconhecido no texto.")
            return
        self._enviar_jobs(docs, forcar=bool(self._forcar.get()), limpar_texto=True)

    def _enviar_jobs(self, docs: list[str], forcar: bool, limpar_texto: bool = False):
        self.status(f"Colocando {len(docs)} documento(s) na fila...")

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao colocar na fila: {erro}")
                return messagebox.showerror("Fila", str(erro))
            novos = res["criados"] + res["reaproveitados"]
            for j in novos:
                self._minhas[j["id"]] = j
            if limpar_texto:
                self._texto_busca.delete("1.0", "end")
                self._contar_documentos()
            self._render_minhas()
            msg = f"{len(res['criados'])} na fila" + (f", {len(res['reaproveitados'])} já estavam na fila"
                                                       if res["reaproveitados"] else "")
            if res["invalidos"]:
                msg += f", {len(res['invalidos'])} inválido(s): {', '.join(res['invalidos'][:5])}"
            self.status(msg + ". Os resultados aparecem na aba Procurar; a fila geral está na aba Fila.")
            self.mostrar(ABA_PROCURAR)
            self._tick_fila(agendar=False)
        self.em_thread(lambda: api.criar_jobs(docs, forcar), fim)

    def limpar_minhas(self):
        self._minhas = {i: j for i, j in self._minhas.items() if j["status"] in ("fila", "rodando")}
        self._render_minhas()

    def _render_minhas(self):
        t = self._tab_minhas
        t.delete(*t.get_children())
        for j in self._minhas.values():
            if j.get("tipo") == "leitura":
                continue
            st, tag = rotulo_job(j)
            r = (j.get("resultado") or {}).get("resultados") or []
            prim = r[0] if r else {}
            certs = ", ".join(x["certificado"]["nome"] for x in r)
            t.insert("", "end", iid=j["id"], tags=(tag,), values=(
                j["documento"], st, certs or ("—" if j["status"] == "ok" else ""), prim.get("empresa") or "",
                prim.get("validade") or "", prim.get("situacao") or "", formatar_data(j.get("terminado_em"))))

    # ── Aba Fila (tempo real) ────────────────────────────────────────────────

    def _tick_fila(self, agendar: bool = True):
        if agendar:
            self.after(INTERVALO_FILA_MS, self._tick_fila)
        if self._consultando_fila or self.bloqueado or not CONFIG["api_secret"]:
            return
        aba = self._aba
        pendentes = [i for i, j in self._minhas.items() if j["status"] in ("fila", "rodando")]
        if aba != ABA_FILA and not pendentes:
            return
        self._consultando_fila = True

        def trabalho():
            geral = api.jobs(limite=500) if aba == ABA_FILA else None
            minhas = api.jobs(ids=pendentes[:150]) if pendentes else None
            return geral, minhas

        def fim(res, erro):
            self._consultando_fila = False
            if erro:
                self._fila_info.configure(text=f"Fila: erro ao consultar a API — {erro}")
                return
            geral, minhas = res
            if geral:
                self._render_fila(geral)
            atualizou = False
            for fonte in (minhas, geral):
                for j in (fonte or {}).get("jobs", []):
                    if j["id"] in self._minhas:
                        if self._minhas[j["id"]]["status"] in ("fila", "rodando") and j["status"] in ("ok", "erro"):
                            self._espelho_sujo = True
                        self._minhas[j["id"]] = j
                        atualizou = True
            if atualizou:
                self._render_minhas()
                restantes = sum(1 for j in self._minhas.values() if j["status"] in ("fila", "rodando"))
                if not restantes and self._espelho_sujo and self._aba == ABA_CNPJS:
                    self.carregar_espelho()
        self.em_thread(trabalho, fim)

    def _render_fila(self, dados: dict):
        c = dados["contagem"]
        self._fila_info.configure(text=(
            f"Na fila: {c['fila']}   ·   Rodando: {c['rodando']}   ·   Concluídos: {c['ok']}   ·   "
            f"Erros: {c['erro']}   ·   {dados.get('workers', '?')} buscas ao mesmo tempo   "
            f"(atualizado {datetime.now():%H:%M:%S})"))
        t = self._tab_fila
        selecao = set(t.selection())
        t.delete(*t.get_children())
        for j in dados["jobs"]:
            st, tag = rotulo_job(j)
            res = j.get("resultado") or {}
            texto = j.get("erro") or (res.get("mensagem") or "").replace("\n", " ")
            t.insert("", "end", iid=j["id"], tags=(tag,), values=(
                j.get("posicao") or "", j["documento"], st, "sim" if j["forcar"] else "não", j.get("cliente") or "—",
                formatar_hora(j.get("criado_em")), f"{j['duracao_s']}s" if j.get("duracao_s") is not None else "",
                texto))
        for iid in selecao & set(t.get_children()):
            t.selection_add(iid)

    def limpar_concluidos(self):
        def fim(res, erro):
            if erro:
                return self.status(f"Erro: {erro}")
            self.status(f"{res['removidos']} job(s) concluído(s) removidos da fila.")
            self._tick_fila(agendar=False)
        self.em_thread(api.limpar_jobs, fim)

    # ── Login ─────────────────────────────────────────────────────────────────
    #   Logar → abre o Chrome → operador faz o login gov.br → clica em "Capturar sessão"
    #   → app captura e envia → API testa. Deu certo: fecha o Chrome (e segue a fila).
    #   Não deu: o Chrome fica aberto para tentar capturar de novo ou cancelar.

    def _barra_login(self, texto: str, ativo: bool):
        self._login_info.configure(text=texto, text_color=("gray10", "gray90") if ativo else "gray55")
        self._btn_capturar.configure(state="normal" if ativo else "disabled",
                                     fg_color=COR_ATIVA if ativo else COR_DESATIVADO)
        self._btn_cancelar.configure(state="normal" if ativo else "disabled",
                                     fg_color="gray40" if ativo else COR_DESATIVADO)

    def logar_inativos(self):
        pendentes = [s["certificado"] for s in self._sessions if not s["ativa"]]
        if not pendentes:
            self.status("Todas as sessões estão ativas.")
            return
        nomes = "\n".join(f"  {c['id']}. {c['nome']}" for c in pendentes)
        if not messagebox.askyesno("Logar inativos", f"Logar em sequência nestes certificados?\n\n{nomes}"):
            return
        self._fila = pendentes[1:]
        self.logar(pendentes[0])

    def logar(self, cert: dict):
        if not self._ocupar():
            return
        login = self._login = ChromeLogin(cert["id"])
        self._login_cert = cert
        self.status(f"Abrindo o Chrome para '{cert['nome']}'...")

        def aberto(_res, erro):
            if erro:
                return self._fim_login(f"Erro ao abrir o Chrome: {erro}")
            self._barra_login(f"Login em andamento: {cert['id']}. {cert['nome']} ({cert['cnpj']})", True)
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
        login, cert = self._login, self._login_cert
        if not login or self._capturando:
            return
        self._capturando = True
        self._btn_capturar.configure(state="disabled")
        self.status(f"Capturando a sessão de '{cert['nome']}'...")

        def fim(dados, erro):
            if self._login is not login:
                return
            if erro:
                return self._falha_captura(f"Não deu para capturar: {erro}")
            self._conferir_e_enviar(cert, dados)
        self.em_thread(login.capturar, fim)

    def _conferir_e_enviar(self, cert: dict, dados: dict):
        destino = cert
        titular = dados.get("titular_cnpj")
        if titular and titular != so_digitos(cert["cnpj"]):
            dono = next((s["certificado"] for s in self._sessions
                         if so_digitos(s["certificado"]["cnpj"]) == titular), None)
            if not dono:
                return self._falha_captura(f"O login entrou com o CNPJ {titular}, que não é de nenhum "
                                           f"certificado cadastrado. Nada foi enviado.")
            if not messagebox.askyesno(
                    "Certificado diferente",
                    f"Você logou com {dono['nome']} ({dono['cnpj']}), não com {cert['nome']}.\n\n"
                    f"Salvar este login na sessão de {dono['nome']}?"):
                return self._falha_captura("Nada foi enviado (certificado diferente do pedido).")
            destino = dono
        elif not titular:
            self.status("Aviso: não consegui ler o CNPJ logado no cabeçalho da página — enviando mesmo assim.")

        self.status(f"Enviando a sessão de '{destino['nome']}' para a API ({len(dados['cookies'])} cookies) "
                    f"— a API está testando...")

        def fim(res, erro):
            if erro:
                return self._falha_captura(f"A API recusou o login de '{destino['nome']}': {erro}")
            if res["ativa"]:
                return self._fim_login(f"✓ '{destino['nome']}' ativa na API — {res['total_recebidas']} CNPJs "
                                       f"em Recebidas.", sucesso=True)
            self._falha_captura(f"A API recebeu o login de '{destino['nome']}', mas não conseguiu usar a "
                                f"sessão: {res.get('motivo')}")
        self.em_thread(lambda: api.enviar_login(destino["id"], dados), fim)

    def _falha_captura(self, mensagem: str):
        """Captura não serviu: o Chrome continua aberto para tentar de novo ou cancelar."""
        self._capturando = False
        if self._login:
            self._btn_capturar.configure(state="normal")
        mensagem += "\n\nO Chrome continua aberto: confira a página e clique em 'Capturar sessão' de novo, ou em 'Cancelar'."
        self.status(mensagem.replace("\n\n", " "))
        messagebox.showwarning("Capturar sessão", mensagem)

    def cancelar_login(self):
        if self._login and messagebox.askyesno("Cancelar login", "Fechar o Chrome e cancelar este login?"):
            self._fim_login("Login cancelado.", avisar=False)

    def _fim_login(self, mensagem: str, sucesso: bool = False, avisar: bool = True):
        login, self._login = self._login, None
        self._login_cert, self._capturando = None, False
        if login:
            threading.Thread(target=login.fechar, daemon=True).start()
        self._ocupado = False
        self._barra_login("Nenhum login em andamento.", False)
        self.status(mensagem)
        if not sucesso:
            if avisar:
                messagebox.showwarning("Login", mensagem)
            self._fila = []
        self.carregar()
        if sucesso and self._fila:
            proximo = self._fila.pop(0)
            self.after(2500, lambda: self.logar(proximo))

    # ── Usar sessão ───────────────────────────────────────────────────────────

    def usar_sessao(self, cert: dict):
        """Abre um Chrome (separado do login) já logado com a sessão salva na API."""
        self.status(f"Abrindo o Chrome com a sessão de '{cert['nome']}'...")

        def trabalho():
            cred   = api.credenciais(cert["id"])
            chrome = ChromeSessao(cert["id"], cred.get("user_agent"))
            return chrome.abrir_com(cred), chrome.aviso

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao usar a sessão de '{cert['nome']}': {erro}")
                return messagebox.showerror("Usar sessão", str(erro))
            url, aviso = res
            if "acesso.gov.br" in url or "login" in url.lower():
                msg = (f"A sessão de '{cert['nome']}' não abriu: a página foi para o login ({url}). "
                       f"Ela pode ter expirado — use 'Verificar' ou faça o login de novo.")
                self.status(msg)
                return messagebox.showwarning("Usar sessão", msg)
            self.status(f"✓ Chrome aberto com a sessão de '{cert['nome']}'." + (f" ({aviso})" if aviso else ""))
        self.em_thread(trabalho, fim)


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()
