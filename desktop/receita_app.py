"""
receita_app.py
==============
App do time para as sessões da Receita Federal (página "Minhas Autorizações de Acesso").

O que faz:
  - Mostra os 9 certificados e se a sessão de cada um está ATIVA na API
    (botão "Verificar" pede para a API abrir a página agora e conferir).
  - LOGAR: abre um Chrome limpo na página de autorizações; você resolve o login gov.br
    com o certificado. Quando a página "Minhas Autorizações" carrega, o app captura
    cookies + storage e envia para a API, que já confere se a sessão funciona.
    "Logar inativos" faz isso em sequência para todos que não estão ativos.
  - CONSULTAR CNPJ: pergunta à API em qual certificado o CNPJ aparece em "Recebidas"
    (empresa, validade e situação).

Configuração (formato .env), da menor para a maior prioridade:
    1. padrão:  API_URL=http://192.168.1.100:3068
    2. embutida no .exe: o desktop/.env usado no build (build_exe.bat)
    3. arquivo .env na mesma pasta do .exe (ou do .py)
    4. variáveis de ambiente API_URL / API_SECRET
Sem API_SECRET em nenhum lugar, o app pede na primeira vez e grava no .env ao lado do .exe.

Rodar:   python receita_app.py          (pip install -r requirements.txt)
Gerar:   build_exe.bat                  (Windows → entrega\receita_app.exe)
"""

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox
from urllib.parse import urlparse

import customtkinter as ctk
import requests
import websocket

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


def _carregar_config() -> dict:
    cfg = {"API_URL": API_URL_PADRAO, "API_SECRET": ""}
    for fonte in (ler_env(ENV_EMBUTIDO), ler_env(ENV_LOCAL),
                  {k: os.environ[k] for k in ("API_URL", "API_SECRET") if os.environ.get(k)}):
        cfg.update({k: v for k, v in fonte.items() if k in cfg and v})
    url = cfg["API_URL"].rstrip("/")
    if "://" not in url:
        url = "http://" + url          # aceita "192.168.1.100:3068"
    return {"api_url": url, "api_secret": cfg["API_SECRET"]}


def salvar_env_local(chave: str, valor: str):
    """Grava/atualiza uma chave no .env ao lado do app (mantém as outras linhas)."""
    linhas = ENV_LOCAL.read_text(encoding="utf-8").splitlines() if ENV_LOCAL.exists() else []
    linhas = [l for l in linhas if not l.strip().startswith(f"{chave}=")] + [f"{chave}={valor}"]
    ENV_LOCAL.write_text("\n".join(linhas) + "\n", encoding="utf-8")


CONFIG = _carregar_config()

URL_AUTORIZACOES = "https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes"
HOST_RECEITA     = "servicos.receitafederal.gov.br"
DOMINIO_COOKIES  = "gov.br"        # só cookies de *.gov.br vão para a API
PORTA_CDP        = 9333            # porta própria: não briga com outro Chrome de debug na máquina
PERFIS_DIR       = BASE_DIR / "_chrome_receita"
ESPERA_LOGIN_S   = 15 * 60         # tempo para o operador concluir o login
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


def so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


# ── API ───────────────────────────────────────────────────────────────────────

class Api:
    def __init__(self, url: str, secret: str):
        self.url, self.secret = url, secret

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

    def sessions(self) -> list[dict]:
        return self._req("GET", "/sessions", timeout=10)["sessions"]

    def verificar(self, session_id: int) -> dict:
        return self._req("POST", f"/sessions/{session_id}/status", timeout=180)

    def verificar_todas(self) -> list[dict]:
        return self._req("POST", "/sessions/status", timeout=600)["sessions"]

    def enviar_login(self, session_id: int, dados: dict) -> dict:
        return self._req("POST", f"/sessions/{session_id}/cookies", json=dados, timeout=180)

    def consultar(self, documento: str) -> dict:
        return self._req("GET", f"/cnpj/{so_digitos(documento)}", timeout=600)


api = Api(CONFIG["api_url"], CONFIG["api_secret"])


# ── Chrome local (login do operador) ──────────────────────────────────────────

def encontrar_chrome() -> str:
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    raise RuntimeError("Google Chrome não encontrado. Instale o Chrome e tente de novo.")


def _cdp_http(caminho: str, timeout: float = 2):
    return requests.get(f"http://127.0.0.1:{PORTA_CDP}{caminho}", timeout=timeout).json()


def cdp(ws_url: str, metodo: str, params: dict | None = None, timeout: float = 15) -> dict:
    """Uma chamada CDP (websocket) numa aba do Chrome."""
    ws = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
    try:
        ws.send(json.dumps({"id": 1, "method": metodo, "params": params or {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(f"CDP {metodo}: {msg['error'].get('message')}")
                return msg.get("result", {})
    finally:
        ws.close()


def avaliar(ws_url: str, expressao: str):
    r = cdp(ws_url, "Runtime.evaluate", {"expression": expressao, "returnByValue": True})
    return r.get("result", {}).get("value")


class ChromeLogin:
    """Um Chrome com perfil limpo e porta de debug, aberto na página de autorizações."""

    def __init__(self, session_id: int):
        self.session_id = session_id
        self.perfil     = PERFIS_DIR / f"session_{session_id}"
        self.processo   = None

    def abrir(self):
        fechar_chrome_debug()
        if self.perfil.exists():
            shutil.rmtree(self.perfil, ignore_errors=True)
        self.processo = subprocess.Popen(
            [encontrar_chrome(), URL_AUTORIZACOES,
             f"--remote-debugging-port={PORTA_CDP}", f"--user-data-dir={self.perfil}",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions",
             "--start-maximized", "--remote-allow-origins=*"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            if self.abas() is not None:
                return
            time.sleep(0.5)
        raise RuntimeError("O Chrome não respondeu na porta de debug.")

    def abas(self) -> list[dict] | None:
        """Abas abertas; None = Chrome fechado."""
        try:
            return [a for a in _cdp_http("/json") if a.get("type") == "page"]
        except Exception:
            return None

    def aba_receita(self) -> dict | None:
        for aba in self.abas() or []:
            if urlparse(aba.get("url", "")).hostname == HOST_RECEITA:
                return aba
        return None

    def pagina_logada(self) -> dict | None:
        """Aba na página de autorizações já montada (login concluído), ou None."""
        aba = self.aba_receita()
        if not aba or "/servico/autorizacoes" not in aba.get("url", ""):
            return None
        try:
            texto = avaliar(aba["webSocketDebuggerUrl"], "document.body ? document.body.innerText : ''") or ""
        except Exception:
            return None
        return aba if "Recebidas" in texto and "Minhas Autoriza" in texto else None

    def capturar(self, aba: dict) -> dict:
        """Cookies do navegador + storage da página + user agent + CNPJ logado."""
        ws = aba["webSocketDebuggerUrl"]
        cookies = cdp(ws, "Network.getAllCookies").get("cookies", [])
        cookies = [c for c in cookies if str(c.get("domain", "")).lstrip(".").endswith(DOMINIO_COOKIES)]
        if not cookies:
            raise RuntimeError("nenhum cookie do gov.br no navegador — o login foi concluído?")
        pagina = avaliar(ws, """JSON.stringify({
            origin: location.origin, url: location.href, ua: navigator.userAgent,
            local: Object.assign({}, localStorage), sessao: Object.assign({}, sessionStorage),
            texto: document.body ? document.body.innerText : ''})""")
        pagina = json.loads(pagina)
        corte  = pagina["texto"].find("Minhas Autoriza")
        cnpjs  = RE_CNPJ.findall(pagina["texto"][:corte] if corte > 0 else "")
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

    def fechar(self):
        fechar_chrome_debug()
        if self.processo and self.processo.poll() is None:
            self.processo.terminate()


def fechar_chrome_debug():
    """Fecha o Chrome que estiver na porta de debug do app (o do login anterior)."""
    try:
        ws = _cdp_http("/json/version").get("webSocketDebuggerUrl")
        if ws:
            cdp(ws, "Browser.close", timeout=5)
            time.sleep(1.5)
    except Exception:
        pass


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


ROTULO_STATUS = {"active": ("● Ativa", COR_ATIVA), "inactive": ("● Inativa", COR_INATIVA),
                 "sem_login": ("○ Sem login", COR_NEUTRA)}


# ── Interface ─────────────────────────────────────────────────────────────────

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f"Receita — Sessões dos certificados  ·  API {CONFIG['api_url']}")
        self.geometry("1050x680")
        self.minsize(860, 520)
        self._ocupado   = False
        self._login     = None          # ChromeLogin em andamento
        self._fila      = []            # certificados esperando login ("Logar inativos")
        self._sessions  = []

        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=16, pady=(14, 4))
        ctk.CTkLabel(topo, text="Sessões da Receita Federal",
                     font=ctk.CTkFont(size=18, weight="bold")).pack(side="left")
        ctk.CTkButton(topo, text="⚙ Secret", width=80, fg_color="gray40", hover_color="gray30",
                      command=lambda: self.pedir_secret("Informe o API_SECRET da API.")).pack(side="right", padx=(6, 0))
        ctk.CTkButton(topo, text="↻ Atualizar", width=100, command=self.carregar).pack(side="right")
        ctk.CTkButton(topo, text="Verificar todas", width=120, command=self.verificar_todas).pack(side="right", padx=6)
        ctk.CTkButton(topo, text="Logar inativos", width=120, fg_color=COR_LOGAR,
                      command=self.logar_inativos).pack(side="right")

        busca = ctk.CTkFrame(self)
        busca.pack(fill="x", padx=16, pady=6)
        ctk.CTkLabel(busca, text="CNPJ:").pack(side="left", padx=(12, 6), pady=10)
        self._cnpj = ctk.CTkEntry(busca, width=220, placeholder_text="00.000.000/0001-00")
        self._cnpj.pack(side="left", pady=10)
        self._cnpj.bind("<Return>", lambda _e: self.consultar())
        ctk.CTkButton(busca, text="Consultar", width=110, command=self.consultar).pack(side="left", padx=8)
        self._resposta = ctk.CTkLabel(busca, text="Pergunte em qual certificado um CNPJ está autorizado.",
                                      anchor="w", justify="left", wraplength=560)
        self._resposta.pack(side="left", fill="x", expand=True, padx=8)

        self._lista = ctk.CTkScrollableFrame(self)
        self._lista.pack(fill="both", expand=True, padx=16, pady=6)

        self._status = ctk.CTkLabel(self, text="", anchor="w", justify="left", wraplength=1000)
        self._status.pack(fill="x", padx=18, pady=(0, 10))

        if CONFIG["api_secret"]:
            self.carregar()
        else:
            self.after(300, lambda: self.pedir_secret("Primeiro uso: informe o API_SECRET da API."))

    def pedir_secret(self, motivo: str):
        """Pede o secret, grava no .env ao lado do app e recarrega a lista."""
        dialogo = ctk.CTkInputDialog(title="Secret da API",
                                     text=f"{motivo}\n\nAPI: {CONFIG['api_url']}\n(fica salvo em {ENV_LOCAL})")
        valor = (dialogo.get_input() or "").strip()
        if not valor:
            if not CONFIG["api_secret"]:
                self.status(f"Sem API_SECRET o app não fala com a API. Clique em '⚙ Secret' ou crie {ENV_LOCAL}.")
            return
        CONFIG["api_secret"] = api.secret = valor
        try:
            salvar_env_local("API_SECRET", valor)
        except OSError as e:
            self.status(f"Secret em uso, mas não consegui gravar {ENV_LOCAL}: {e}")
        self.carregar()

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
                self.after(200, lambda: self.pedir_secret(f"A API recusou o secret ({erro})."))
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
                      command=lambda c=cert: self.verificar(c)).pack(side="left")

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

    # ── Consultar CNPJ ────────────────────────────────────────────────────────

    def consultar(self):
        doc = so_digitos(self._cnpj.get())
        if len(doc) not in (11, 14):
            self._resposta.configure(text="Digite um CNPJ (14 dígitos) ou CPF (11 dígitos).", text_color=COR_INATIVA)
            return
        if not self._ocupar():
            return
        self._resposta.configure(text="Consultando... (a API confere as sessões e lê as autorizações)",
                                 text_color="gray60")

        def fim(res, erro):
            self._ocupado = False
            if erro:
                self._resposta.configure(text=f"Erro: {erro}", text_color=COR_INATIVA)
                return
            cor = COR_ATIVA if res["encontrado"] else (COR_INATIVA if not res["completo"] else "gray70")
            self._resposta.configure(text=res["mensagem"], text_color=cor)
            self.carregar()
        self.em_thread(lambda: api.consultar(doc), fim)

    # ── Login ─────────────────────────────────────────────────────────────────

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
        self._login = ChromeLogin(cert["id"])
        self.status(f"Abrindo o Chrome para '{cert['nome']}'...")

        def aberto(_res, erro):
            if erro:
                return self._fim_login(f"Erro ao abrir o Chrome: {erro}")
            self.status(f"Faça o login gov.br com o certificado {cert['razao_social']} ({cert['cnpj']}). "
                        f"O app captura sozinho quando a página 'Minhas Autorizações' abrir.")
            threading.Thread(target=self._vigiar, args=(cert, self._login), daemon=True).start()
        self.em_thread(self._login.abrir, aberto)

    def _vigiar(self, cert: dict, login: ChromeLogin):
        """Espera o Chrome chegar logado na página de autorizações."""
        fim, sem_chrome = time.time() + ESPERA_LOGIN_S, 0
        while time.time() < fim and self._login is login:
            time.sleep(2)
            if login.abas() is None:
                sem_chrome += 1
                if sem_chrome >= 3:
                    return self.after(0, lambda: self._fim_login("Chrome fechado antes de concluir o login."))
                continue
            sem_chrome = 0
            aba = login.pagina_logada()
            if aba:
                time.sleep(3)   # deixa a página terminar de gravar cookies/storage
                try:
                    dados = login.capturar(login.aba_receita() or aba)
                except Exception as e:
                    return self.after(0, lambda e=e: self._fim_login(f"Falha ao capturar a sessão: {e}"))
                return self.after(0, lambda: self._conferir_e_enviar(cert, dados))
        if self._login is login:
            self.after(0, lambda: self._fim_login("Tempo esgotado esperando o login."))

    def _conferir_e_enviar(self, cert: dict, dados: dict):
        destino = cert
        titular = dados.get("titular_cnpj")
        if titular and titular != so_digitos(cert["cnpj"]):
            dono = next((s["certificado"] for s in self._sessions
                         if so_digitos(s["certificado"]["cnpj"]) == titular), None)
            if not dono:
                return self._fim_login(f"O login entrou com o CNPJ {titular}, que não é de nenhum certificado "
                                       f"cadastrado. Nada foi enviado.")
            if not messagebox.askyesno(
                    "Certificado diferente",
                    f"Você logou com {dono['nome']} ({dono['cnpj']}), não com {cert['nome']}.\n\n"
                    f"Salvar este login na sessão de {dono['nome']}?"):
                return self._fim_login("Login descartado (certificado diferente do pedido).")
            destino = dono
        elif not titular:
            self.status("Aviso: não consegui ler o CNPJ logado no cabeçalho da página — enviando mesmo assim.")

        self.status(f"Enviando a sessão de '{destino['nome']}' para a API ({len(dados['cookies'])} cookies)...")

        def fim(res, erro):
            if erro:
                return self._fim_login(f"A API recusou o login de '{destino['nome']}': {erro}")
            if res["ativa"]:
                self._fim_login(f"✓ '{destino['nome']}' ativa na API — {res['total_recebidas']} CNPJs em Recebidas.",
                                sucesso=True)
            else:
                self._fim_login(f"A API recebeu o login de '{destino['nome']}', mas não conseguiu usar a sessão: "
                                f"{res.get('motivo')}")
        self.em_thread(lambda: api.enviar_login(destino["id"], dados), fim)

    def _fim_login(self, mensagem: str, sucesso: bool = False):
        login, self._login = self._login, None
        if login:
            threading.Thread(target=login.fechar, daemon=True).start()
        self._ocupado = False
        self.status(mensagem)
        if not sucesso:
            messagebox.showwarning("Login", mensagem)
            self._fila = []
        self.carregar()
        if sucesso and self._fila:
            proximo = self._fila.pop(0)
            self.after(2500, lambda: self.logar(proximo))


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()
