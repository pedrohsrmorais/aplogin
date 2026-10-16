"""
ecac_launcher.py
================
App para o time abrir o eCAC com a sessão ativa do servidor.
Busca as sessions via API ops/, exibe numa janela customtkinter,
e ao clicar abre o Chrome local com os cookies injetados via Playwright.

Também permite RENOVAR uma sessão: o usuário faz o login manualmente
no Chrome local, o app captura os cookies e envia para a API.
Renovação exige senha "teclado".

CNPJ: cada sessão tem um campo CNPJ opcional. Se preenchido, o app
intercepta cada resposta do hCaptcha e aproveita o token resolvido para
disparar automaticamente um POST de troca de CNPJ — invisível ao usuário.
"""

import json
import os
import platform
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
import customtkinter as ctk
from tkinter import messagebox

# ══════════════════════════════════════════════════════════════════════════════
# Detecção automática de SO — não precisa mais mudar manualmente
# ══════════════════════════════════════════════════════════════════════════════
MODO_WINDOWS = platform.system() == "Windows"
DEBUG        = True    # False = sem prints de debug (use False ao compilar)
# ══════════════════════════════════════════════════════════════════════════════

SENHA_RENOVAR = "teclado"


def dbg(msg: str):
    """Print de debug — silenciado quando DEBUG=False."""
    if DEBUG:
        print(f"[DBG] {msg}")


# ── Configuração ──────────────────────────────────────────────────────────────

API_BASE   = "http://192.168.4.175:3067"
API_SECRET = "naruto_ep_48_e_49"
URL_ECAC   = "https://cav.receita.fazenda.gov.br/ecac/#"
URL_LOGIN  = "https://cav.receita.fazenda.gov.br/autenticacao/login/govbrsso"
PORTA_CDP  = 9222
BASE_DIR   = Path(__file__).resolve().parent
PERFIL_DIR = BASE_DIR / "_chrome_profile_ecac"

# Endpoint de troca de CNPJ PJ no eCAC
ECAC_MUDAR_PAPEL_URL = (
    "https://cav.receita.fazenda.gov.br/autenticacao/api/mudarpapel/procuradorpj"
)
# sitekey fixo do hCaptcha do eCAC (aparece em todos os checksiteconfig)
ECAC_HCAPTCHA_SITEKEY = "48378d4b-eb31-409e-904d-e0c3f0aaa655"

CHROME_PATHS_WINDOWS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
]
CHROME_PATHS_LINUX = [
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/snap/bin/chromium",
]

COR_ATIVA    = "#2e9e5b"
COR_INATIVA  = "#c0392b"
COR_RENOVAR  = "#1a6aad"

# Mapeamento sameSite API → Playwright
SAMESITE_MAP = {
    "strict":         "Strict",
    "lax":            "Lax",
    "none":           "None",
    "no_restriction": "None",
    "unspecified":    "Lax",
}

# ── API ───────────────────────────────────────────────────────────────────────

def _headers():
    return {"x-api-secret": API_SECRET, "Content-Type": "application/json"}


def listar_sessions() -> list[dict]:
    dbg(f"GET {API_BASE}/api/ops/sessions")
    r = requests.get(f"{API_BASE}/api/ops/sessions", headers=_headers(), timeout=10)
    r.raise_for_status()
    sessions = r.json().get("sessions", [])
    dbg(f"listar_sessions → {len(sessions)} sessões")
    return sessions


def buscar_session(session_id) -> dict:
    dbg(f"GET {API_BASE}/api/ops/sessions/{session_id}")
    r = requests.get(
        f"{API_BASE}/api/ops/sessions/{session_id}",
        headers=_headers(),
        timeout=15,
    )
    if r.status_code == 503:
        data = r.json()
        raise RuntimeError(
            f"Sessão '{data.get('nome')}' existe mas não está ativa.\n"
            "Aguarde ou use o botão Renovar."
        )
    r.raise_for_status()
    data = r.json()
    dbg(f"buscar_session({session_id}) → status={data.get('status')} cookies={data.get('total_cookies')}")
    return data


def enviar_cookies_api(session_id, cookies_api: list) -> dict:
    """Envia cookies capturados localmente para a API salvar na sessão."""
    url = f"{API_BASE}/api/sessions/{session_id}/cookies"
    dbg(f"POST {url} com {len(cookies_api)} cookies")
    r = requests.post(url, headers=_headers(), json={"cookies": cookies_api}, timeout=15)
    r.raise_for_status()
    return r.json()


# ── Chrome ────────────────────────────────────────────────────────────────────

def encontrar_chrome() -> str:
    paths = CHROME_PATHS_WINDOWS if MODO_WINDOWS else CHROME_PATHS_LINUX
    for c in paths:
        if os.path.exists(c):
            dbg(f"Chrome encontrado: {c}")
            return c
    so = "Windows" if MODO_WINDOWS else "Linux"
    raise RuntimeError(
        f"Chrome não encontrado no {so}.\nInstale o Google Chrome e tente novamente."
    )


def fechar_chrome():
    if MODO_WINDOWS:
        dbg("Fechando Chrome via taskkill")
        subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    else:
        dbg("Fechando Chrome via pkill")
        subprocess.run(["pkill", "-f", "chrome"], capture_output=True)


def aguardar_chrome(porta: int, tentativas: int = 30, intervalo: float = 0.5) -> bool:
    url = f"http://localhost:{porta}/json"
    dbg(f"Aguardando Chrome em {url}...")
    for i in range(tentativas):
        try:
            if requests.get(url, timeout=2).status_code == 200:
                dbg(f"Chrome respondeu na tentativa {i+1}")
                return True
        except Exception:
            pass
        time.sleep(intervalo)
    dbg("Chrome não respondeu")
    return False


def url_atual_chrome(porta: int = PORTA_CDP) -> str | None:
    """Retorna a URL da aba ativa do Chrome via CDP."""
    try:
        r = requests.get(f"http://localhost:{porta}/json", timeout=2)
        tabs = r.json()
        for tab in tabs:
            if tab.get("type") == "page":
                return tab.get("url", "")
        return tabs[0].get("url") if tabs else None
    except Exception:
        return None


def login_concluido(url: str | None) -> bool:
    if not url:
        return False
    return "cav.receita.fazenda.gov.br/ecac" in url and "login" not in url.lower()


# ── Conversão de cookies ──────────────────────────────────────────────────────

def converter_cookies_para_playwright(cookies_raw: list) -> list[dict]:
    """Formato da API → formato do Playwright para injetar no Chrome."""
    resultado = []
    for i, c in enumerate(cookies_raw):
        samesite_raw = c.get("samesite")
        samesite = SAMESITE_MAP.get((samesite_raw or "").lower(), "Lax") if samesite_raw else "Lax"

        cookie = {
            "name":     c["nome"],
            "value":    c["valor"],
            "domain":   c["dominio"],
            "path":     c["path"],
            "httpOnly": bool(c.get("http_only", False)),
            "secure":   bool(c.get("secure", False)),
            "sameSite": samesite,
        }
        expira = c.get("expira")
        if expira:
            try:
                cookie["expires"] = datetime.fromisoformat(
                    expira.replace("Z", "+00:00")
                ).timestamp()
            except ValueError:
                dbg(f"Cookie [{i}] expira inválido: {expira!r}")

        dbg(f"Cookie [{i}] {c['nome']!r} sameSite={samesite!r}")
        resultado.append(cookie)

    dbg(f"converter_cookies_para_playwright → {len(resultado)} cookies")
    return resultado


def converter_cookies_para_api(cookies_cdp: list) -> list[dict]:
    """
    Formato CDP (capturado do Chrome local) → formato da API para salvar no servidor.
    """
    SAMESITE_REVERSO = {"Strict": "Strict", "Lax": "Lax", "None": "None"}
    resultado = []
    for c in cookies_cdp:
        cookie = {
            "nome":      c.get("name", ""),
            "valor":     c.get("value", ""),
            "dominio":   c.get("domain", ""),
            "path":      c.get("path", "/"),
            "http_only": bool(c.get("httpOnly", False)),
            "secure":    bool(c.get("secure", False)),
            "samesite":  SAMESITE_REVERSO.get(c.get("sameSite", ""), "Lax"),
            "expira":    None,
        }
        expires = c.get("expires")
        if expires and expires > 0:
            try:
                cookie["expira"] = datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
            except Exception:
                pass
        resultado.append(cookie)

    dbg(f"converter_cookies_para_api → {len(resultado)} cookies")
    return resultado


def extrair_cookies_chrome(porta: int = PORTA_CDP) -> list[dict]:
    """Extrai todos os cookies do Chrome via CDP (WebSocket)."""
    import websocket  # websocket-client

    tabs = requests.get(f"http://localhost:{porta}/json", timeout=5).json()
    ws_url = None
    for tab in tabs:
        if tab.get("type") == "page":
            ws_url = tab.get("webSocketDebuggerUrl")
            break
    if not ws_url:
        raise RuntimeError("Nenhuma aba encontrada no Chrome para extrair cookies")

    dbg(f"CDP WebSocket: {ws_url}")

    result = {}
    ev = threading.Event()

    def on_message(ws, msg):
        data = json.loads(msg)
        if data.get("id") == 1:
            result["cookies"] = data.get("result", {}).get("cookies", [])
            ev.set()

    ws = websocket.WebSocketApp(ws_url, on_message=on_message)
    t = threading.Thread(target=ws.run_forever, daemon=True)
    t.start()
    time.sleep(0.5)
    ws.send(json.dumps({"id": 1, "method": "Network.getAllCookies"}))
    ev.wait(timeout=10)
    ws.close()

    cookies = result.get("cookies", [])
    dbg(f"extrair_cookies_chrome → {len(cookies)} cookies brutos")
    dominios_relevantes = ["receita.fazenda.gov.br", "sso.acesso.gov.br", "hcaptcha.com"]
    filtrados = [
        c for c in cookies
        if any(d in c.get("domain", "") for d in dominios_relevantes)
    ]
    dbg(f"extrair_cookies_chrome → {len(filtrados)} cookies após filtro")
    return filtrados


# ── Interceptador de CNPJ via hCaptcha ───────────────────────────────────────

def _trocar_cnpj_com_token(token: str, cnpj: str, cookies_playwright: list) -> None:
    """
    Dispara POST para /mudarpapel/procuradorpj usando o token hCaptcha
    já resolvido pelo browser. Roda em thread separada para não bloquear
    o request original do usuário.

    O eCAC espera um form-encoded POST com os campos:
      - NIPapel          → CNPJ (só dígitos)
      - TipoPapel        → 3   (procurador PJ)
      - TinoNIPapel      → 2
      - h-captcha-response → token resolvido
    """
    cnpj_limpo = cnpj.replace(".", "").replace("/", "").replace("-", "").strip()
    dbg(f"_trocar_cnpj_com_token: CNPJ={cnpj_limpo} token={token[:30]}...")

    # Monta o cookie header a partir dos cookies da sessão para autenticar o POST
    cookie_str = "; ".join(
        f"{c['name']}={c['value']}"
        for c in cookies_playwright
        if "receita.fazenda.gov.br" in c.get("domain", "")
    )

    headers = {
        "Content-Type":  "application/x-www-form-urlencoded",
        "Referer":       "https://cav.receita.fazenda.gov.br/ecac/",
        "Origin":        "https://cav.receita.fazenda.gov.br",
        "Cookie":        cookie_str,
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Safari/537.36"
        ),
    }

    payload = {
        "NIPapel":             cnpj_limpo,
        "TipoPapel":           "3",
        "TinoNIPapel":         "2",
        "h-captcha-response":  token,
    }

    try:
        r = requests.post(
            ECAC_MUDAR_PAPEL_URL,
            data=payload,
            headers=headers,
            timeout=10,
        )
        dbg(f"_trocar_cnpj_com_token: status={r.status_code} body={r.text[:120]}")
    except Exception as e:
        dbg(f"_trocar_cnpj_com_token: erro na requisição: {e}")


def instalar_interceptador_cnpj(page, cnpj: str, cookies_playwright: list) -> None:
    """
    Intercepta SOMENTE o endpoint getcaptcha do hCaptcha.
    Ao receber o token P1_..., faz a troca de CNPJ de forma SÍNCRONA antes
    de devolver a resposta ao browser — garantindo que o CNPJ já está certo
    quando o portal processar a ação do usuário.

    Não registra rota para nada mais: checksiteconfig, hcaptcha.html e todo
    o restante passam direto pelo Chrome sem toque algum.
    """
    sitekey = ECAC_HCAPTCHA_SITEKEY
    dbg(f"instalar_interceptador_cnpj: CNPJ={cnpj} sitekey={sitekey}")

    def handle_getcaptcha(route, request):
        # Deixa o request ir ao servidor e captura a resposta
        response = route.fetch()
        try:
            body = response.json()
            token = body.get("generated_pass_UUID") or body.get("pass")
            if token and isinstance(token, str) and token.startswith("P1_"):
                dbg(f"interceptador: token ({token[:30]}...) — trocando CNPJ ANTES de responder")
                # Síncrono: bloqueia até a troca completar, DEPOIS libera a resposta
                _trocar_cnpj_com_token(token, cnpj, cookies_playwright)
                dbg("interceptador: troca concluída — liberando resposta para o browser")
            else:
                dbg(f"interceptador: getcaptcha sem token P1_: {str(body)[:120]}")
        except Exception as e:
            dbg(f"interceptador: erro: {e}")
        # Devolve a resposta original ao browser (com ou sem troca)
        route.fulfill(response=response)

    # Intercepta APENAS o endpoint de resolução do hCaptcha — nada mais
    page.route(f"**/getcaptcha/{sitekey}**", handle_getcaptcha)
    dbg("interceptador_cnpj instalado (route síncrono, só getcaptcha)")


# ── Abrir eCAC com cookies da API ─────────────────────────────────────────────

def abrir_ecac(cookies_raw: list, cnpj_alvo: str | None = None):
    """
    Fecha Chrome anterior, abre novo com perfil dedicado, injeta cookies.
    Se cnpj_alvo for informado, instala interceptador que troca o CNPJ
    automaticamente a cada token hCaptcha resolvido pelo portal.

    O interceptador roda em background enquanto o Playwright mantém
    conexão com o Chrome. A conexão fica aberta indefinidamente em uma
    thread separada — se o Chrome fechar, a thread encerra sozinha.
    """
    from playwright.sync_api import sync_playwright

    dbg(f"abrir_ecac: {len(cookies_raw)} cookies | cnpj_alvo={cnpj_alvo!r}")

    fechar_chrome()
    time.sleep(2)

    if PERFIL_DIR.exists():
        dbg(f"Removendo perfil antigo: {PERFIL_DIR}")
        shutil.rmtree(PERFIL_DIR, ignore_errors=True)

    chrome = encontrar_chrome()
    dbg(f"Abrindo Chrome: {chrome}")
    processo = subprocess.Popen(
        [
            chrome, URL_ECAC,
            f"--remote-debugging-port={PORTA_CDP}",
            f"--user-data-dir={PERFIL_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--start-maximized",
            "--remote-allow-origins=*",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not aguardar_chrome(PORTA_CDP):
        raise RuntimeError("Chrome não respondeu. Verifique se há outro Chrome aberto.")

    cookies_playwright = converter_cookies_para_playwright(cookies_raw)

    # ── Injeta cookies e recarrega ────────────────────────────────────────────
    # Playwright conecta, injeta e recarrega — isso é rápido e síncrono.
    # Se há cnpj_alvo, a conexão permanece aberta em uma thread separada
    # para o interceptador continuar funcionando enquanto o Chrome estiver aberto.

    pw_instance = sync_playwright().start()
    browser = pw_instance.chromium.connect_over_cdp(f"http://localhost:{PORTA_CDP}")
    context = browser.contexts[0]

    dbg(f"Injetando {len(cookies_playwright)} cookies...")
    context.add_cookies(cookies_playwright)

    page = context.pages[0]
    dbg("Recarregando...")
    page.reload(wait_until="domcontentloaded", timeout=60_000)
    url_final = page.url
    expirada  = "login" in url_final.lower()
    dbg(f"URL final: {url_final} | expirada={expirada}")

    if cnpj_alvo and not expirada:
        # Instala o interceptador e mantém a conexão viva em background
        instalar_interceptador_cnpj(page, cnpj_alvo, cookies_playwright)

        def manter_conexao():
            """Fica vivo enquanto o Chrome estiver aberto."""
            dbg("manter_conexao: thread iniciada")
            try:
                while True:
                    try:
                        _ = browser.contexts
                        time.sleep(1)
                    except Exception:
                        dbg("manter_conexao: browser desconectado, encerrando thread")
                        break
            except Exception as e:
                dbg(f"manter_conexao: exceção inesperada: {e}")
            finally:
                try:
                    pw_instance.stop()
                except Exception:
                    pass
                # Suprime o EPIPE do Node.js que aparece no stderr quando o
                # Playwright driver tenta escrever após o Chrome fechar
                import sys
                sys.stderr = open(os.devnull, "w")
            dbg("manter_conexao: thread encerrada")

        threading.Thread(target=manter_conexao, daemon=True).start()
        dbg(f"Interceptador de CNPJ {cnpj_alvo} ativo em background")
    else:
        # Sem cnpj_alvo: encerra a conexão Playwright imediatamente
        try:
            browser.close()
        except Exception:
            pass
        try:
            pw_instance.stop()
        except Exception:
            pass

    return processo, url_final, expirada


# ── Abrir Chrome para renovação manual ────────────────────────────────────────

def abrir_chrome_renovacao():
    """Abre Chrome com perfil limpo apontando para o login do eCAC."""
    fechar_chrome()
    time.sleep(2)

    if PERFIL_DIR.exists():
        shutil.rmtree(PERFIL_DIR, ignore_errors=True)

    chrome = encontrar_chrome()
    dbg(f"Abrindo Chrome para renovação: {chrome}")
    subprocess.Popen(
        [
            chrome, URL_LOGIN,
            f"--remote-debugging-port={PORTA_CDP}",
            f"--user-data-dir={PERFIL_DIR}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--start-maximized",
            "--remote-allow-origins=*",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if not aguardar_chrome(PORTA_CDP):
        raise RuntimeError("Chrome não respondeu ao abrir para renovação.")

    dbg("Chrome de renovação aberto e respondendo")


# ── Helpers UI ────────────────────────────────────────────────────────────────

def parse_iso(v):
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def formatar_data(v):
    dt = parse_iso(v)
    return dt.astimezone().strftime("%d/%m %H:%M") if dt else "—"


# ── Interface ─────────────────────────────────────────────────────────────────

class DialogSenha(ctk.CTkToplevel):
    """Diálogo modal para pedir senha de renovação."""

    def __init__(self, parent, nome_session: str):
        super().__init__(parent)
        self.title("Renovar sessão")
        self.geometry("380x180")
        self.resizable(False, False)
        self.grab_set()
        self.result = None

        ctk.CTkLabel(
            self,
            text=f"Renovar: {nome_session}",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).pack(pady=(20, 4))
        ctk.CTkLabel(
            self,
            text="Digite a senha para renovar esta sessão:",
            font=ctk.CTkFont(size=12),
            text_color="gray60",
        ).pack()

        self._entry = ctk.CTkEntry(self, show="•", width=200)
        self._entry.pack(pady=12)
        self._entry.focus()
        self._entry.bind("<Return>", lambda e: self._ok())

        btns = ctk.CTkFrame(self, fg_color="transparent")
        btns.pack()
        ctk.CTkButton(btns, text="Confirmar", width=110, command=self._ok).pack(side="left", padx=6)
        ctk.CTkButton(btns, text="Cancelar", width=110, fg_color="gray40",
                      hover_color="gray30", command=self.destroy).pack(side="left", padx=6)

        self.wait_window()

    def _ok(self):
        self.result = self._entry.get()
        self.destroy()


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("eCAC — Acesso Rápido")
        self.geometry("900x520")
        self.minsize(700, 400)
        self._abrindo     = False
        self._renovando   = None
        self._vigia_token = 0

        # ── Topo ──────────────────────────────────────────────────────────────
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=16, pady=(14, 4))

        titulo = ctk.CTkFrame(topo, fg_color="transparent")
        titulo.pack(side="left")
        ctk.CTkLabel(
            titulo, text="eCAC — Acesso Rápido",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(side="left")

        cor_badge   = "#1a6aad" if MODO_WINDOWS else "#6b3fa0"
        texto_badge = "🪟 Windows" if MODO_WINDOWS else "🐧 Linux"
        ctk.CTkLabel(
            titulo, text=texto_badge,
            font=ctk.CTkFont(size=11), text_color="white",
            fg_color=cor_badge, corner_radius=6, padx=8, pady=2,
        ).pack(side="left", padx=(10, 0))

        if DEBUG:
            ctk.CTkLabel(
                titulo, text="🐛 DEBUG",
                font=ctk.CTkFont(size=11), text_color="white",
                fg_color="#b7791f", corner_radius=6, padx=8, pady=2,
            ).pack(side="left", padx=(6, 0))

        ctk.CTkButton(topo, text="↻ Atualizar", width=100,
                      command=self._carregar).pack(side="right")

        # ── Lista scrollável ──────────────────────────────────────────────────
        self._frame_lista = ctk.CTkScrollableFrame(self)
        self._frame_lista.pack(fill="both", expand=True, padx=16, pady=8)

        # ── Status bar ────────────────────────────────────────────────────────
        self._lbl_status = ctk.CTkLabel(
            self, text="Carregando...", anchor="w", font=ctk.CTkFont(size=12)
        )
        self._lbl_status.pack(fill="x", padx=18, pady=(0, 10))

        self._carregar()

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _status(self, texto: str):
        dbg(f"status → {texto}")
        self._lbl_status.configure(text=texto)

    def _em_thread(self, alvo, ao_terminar):
        def rodar():
            try:
                res, err = alvo(), None
            except Exception as e:
                res, err = None, e
            self.after(0, lambda: ao_terminar(res, err))
        threading.Thread(target=rodar, daemon=True).start()

    # ── Carregar lista ────────────────────────────────────────────────────────

    def _carregar(self):
        self._status("Buscando sessões...")
        for w in self._frame_lista.winfo_children():
            w.destroy()

        def buscar():
            try:
                return listar_sessions(), None
            except Exception as e:
                dbg(f"Erro listar_sessions: {e}")
                return None, e

        def exibir(sessions, erro):
            if erro:
                self._status(f"Erro ao conectar na API: {erro}")
                ctk.CTkLabel(
                    self._frame_lista,
                    text=f"Não foi possível conectar em {API_BASE}.\n{erro}",
                    text_color=COR_INATIVA,
                ).pack(pady=20)
                return
            if not sessions:
                self._status("Nenhuma sessão encontrada.")
                return
            ativas = sum(1 for s in sessions if s.get("status") == "active")
            self._status(
                f"{ativas}/{len(sessions)} sessões ativas  ·  "
                f"atualizado {datetime.now():%H:%M:%S}"
            )
            for s in sessions:
                self._criar_card(s)

        threading.Thread(
            target=lambda: self.after(0, lambda: exibir(*buscar())),
            daemon=True,
        ).start()

    # ── Cards ─────────────────────────────────────────────────────────────────

    def _criar_card(self, s: dict):
        ativa      = s.get("status") == "active"
        cor_status = COR_ATIVA if ativa else COR_INATIVA
        txt_status = "● Ativa" if ativa else "● Inativa"
        sid        = s.get("id")
        nome       = s.get("nome") or "—"

        card = ctk.CTkFrame(self._frame_lista)
        card.pack(fill="x", padx=4, pady=4)
        card.grid_columnconfigure(1, weight=1)

        # Status
        ctk.CTkLabel(
            card, text=txt_status, text_color=cor_status,
            font=ctk.CTkFont(weight="bold"), width=80,
        ).grid(row=0, column=0, padx=(12, 4), pady=(10, 2), sticky="w")

        # Nome + CNPJ titular
        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, padx=4, pady=(10, 2), sticky="w")
        ctk.CTkLabel(info, text=nome, font=ctk.CTkFont(weight="bold")).pack(anchor="w")
        cnpj_titular = s.get("cnpj") or ""
        if cnpj_titular:
            ctk.CTkLabel(
                info, text=f"CNPJ titular: {cnpj_titular}",
                font=ctk.CTkFont(size=11), text_color="gray60",
            ).pack(anchor="w")

        # Campo CNPJ alvo
        cnpj_frame = ctk.CTkFrame(card, fg_color="transparent")
        cnpj_frame.grid(row=0, column=2, padx=(4, 8), pady=(10, 2), sticky="w")
        ctk.CTkLabel(
            cnpj_frame, text="CNPJ p/ abrir:",
            font=ctk.CTkFont(size=11), text_color="gray60",
        ).pack(anchor="w")
        cnpj_entry = ctk.CTkEntry(
            cnpj_frame, width=150, placeholder_text="00.000.000/0001-00"
        )
        cnpj_entry.pack(anchor="w")

        # Datas
        datas = ctk.CTkFrame(card, fg_color="transparent")
        datas.grid(row=0, column=3, padx=(4, 12), pady=(10, 2), sticky="e")
        ctk.CTkLabel(
            datas, text=f"Login: {formatar_data(s.get('logged_in_at'))}",
            font=ctk.CTkFont(size=11), text_color="gray60",
        ).pack(anchor="e")
        ctk.CTkLabel(
            datas, text=f"Uso:   {formatar_data(s.get('last_used_at'))}",
            font=ctk.CTkFont(size=11), text_color="gray60",
        ).pack(anchor="e")

        # Botões
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.grid(row=0, column=4, padx=(4, 12), pady=10)

        ctk.CTkButton(
            btns,
            text="Abrir no Chrome" if ativa else "Indisponível",
            width=140,
            fg_color=COR_ATIVA if ativa else "gray40",
            hover_color="#24804a" if ativa else "gray40",
            state="normal" if ativa else "disabled",
            command=lambda _sid=sid, _nome=nome, _e=cnpj_entry: self._abrir(
                _sid, _nome, _e.get().strip() or None
            ),
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            btns,
            text="🔄 Renovar",
            width=100,
            fg_color=COR_RENOVAR,
            hover_color="#145085",
            command=lambda _sid=sid, _nome=nome, _s=s: self._iniciar_renovacao(
                _sid, _nome, _s
            ),
        ).pack(side="left")

        # Erro (se inativa)
        erro_msg = s.get("error_message")
        if erro_msg and not ativa:
            ctk.CTkLabel(
                card, text=erro_msg, text_color=COR_INATIVA,
                font=ctk.CTkFont(size=11), wraplength=580, justify="left",
            ).grid(row=1, column=0, columnspan=5, padx=12, pady=(0, 6), sticky="w")

    # ── Abrir sessão existente ────────────────────────────────────────────────

    def _abrir(self, session_id, nome: str, cnpj_alvo: str | None):
        if self._abrindo or self._renovando is not None:
            self._status("Aguarde a operação atual terminar.")
            return
        self._abrindo = True

        if cnpj_alvo:
            self._status(
                f"Abrindo '{nome}' com CNPJ {cnpj_alvo} "
                f"— troca automática ativa a cada ação no portal..."
            )
        else:
            self._status(f"Buscando cookies de '{nome}'...")

        def trabalho():
            data    = buscar_session(session_id)
            cookies = data.get("cookies", [])
            dbg(f"Cookies para '{nome}': {len(cookies)}")
            return abrir_ecac(cookies, cnpj_alvo=cnpj_alvo)

        def concluir(res, erro):
            self._abrindo = False
            if erro:
                self._status(f"Erro: {erro}")
                messagebox.showerror("Erro ao abrir", str(erro))
                return

            _, url_final, expirada = res

            if expirada:
                self._status(f"⚠ Sessão '{nome}' expirada — redirecionou para login.")
                messagebox.showwarning(
                    "Sessão expirada",
                    f"A sessão '{nome}' expirou.\nUse o botão Renovar.",
                )
            elif cnpj_alvo:
                self._status(
                    f"✓ Chrome aberto com '{nome}' — CNPJ {cnpj_alvo} será aplicado "
                    f"automaticamente a cada ação no portal (invisível ao usuário)"
                )
            else:
                self._status(f"✓ Chrome aberto com a sessão '{nome}' — {url_final}")

        self._em_thread(trabalho, concluir)

    # ── Renovar sessão ────────────────────────────────────────────────────────

    def _iniciar_renovacao(self, session_id, nome: str, s: dict):
        if self._abrindo or self._renovando is not None:
            self._status("Aguarde a operação atual terminar.")
            return

        dlg = DialogSenha(self, nome)
        senha = dlg.result
        if not senha:
            return
        if senha != SENHA_RENOVAR:
            messagebox.showerror("Senha incorreta", "Senha incorreta. Renovação cancelada.")
            self._status("Renovação cancelada — senha incorreta.")
            return

        self._renovando = session_id
        self._status(f"Abrindo Chrome para renovar '{nome}'... faça o login manualmente.")

        def abrir():
            abrir_chrome_renovacao()

        def chrome_aberto(_, err):
            if err:
                self._renovando = None
                self._status(f"Erro ao abrir Chrome: {err}")
                messagebox.showerror("Erro", str(err))
                return
            self._status(
                f"Chrome aberto! Faça login com o certificado de '{nome}'. "
                f"O app detecta sozinho quando o login terminar."
            )
            messagebox.showinfo(
                "Chrome aberto",
                f"O Chrome foi aberto na página de login do eCAC.\n\n"
                f"1. Resolva o captcha\n"
                f"2. Selecione o certificado: {nome}\n\n"
                f"Quando chegar no portal (/ecac) o app captura e envia "
                f"os cookies automaticamente.",
            )
            self._iniciar_vigia(session_id, nome)

        self._em_thread(abrir, chrome_aberto)

    def _iniciar_vigia(self, session_id, nome: str):
        """Fica verificando a URL do Chrome até detectar login concluído."""
        self._vigia_token += 1
        token = self._vigia_token
        dbg(f"Vigia iniciada token={token} para session_id={session_id}")

        def vigiar():
            falhas = 0
            while token == self._vigia_token and self._renovando == session_id:
                time.sleep(2)
                url = url_atual_chrome()
                falhas = 0 if url is not None else falhas + 1
                dbg(f"Vigia [{token}] url={url} falhas={falhas}")

                if falhas >= 5:
                    self.after(0, lambda: self._vigia_chrome_fechou(nome))
                    return

                if login_concluido(url):
                    dbg(f"Vigia [{token}] login detectado em {url}")
                    self.after(0, lambda: self._capturar_e_enviar(session_id, nome))
                    return

        threading.Thread(target=vigiar, daemon=True).start()

    def _vigia_chrome_fechou(self, nome: str):
        if self._renovando is None:
            return
        self._renovando = None
        self._status(
            "Chrome fechado antes de completar o login. "
            "Clique em Renovar para tentar de novo."
        )

    def _capturar_e_enviar(self, session_id, nome: str):
        """Chamado quando o login é detectado: extrai cookies e envia para a API."""
        if self._renovando != session_id:
            return
        self._status(f"Login detectado! Capturando cookies de '{nome}'...")

        time.sleep(3)

        def capturar():
            cookies_cdp = extrair_cookies_chrome()
            if not cookies_cdp:
                raise RuntimeError("Nenhum cookie capturado após o login.")
            cookies_api = converter_cookies_para_api(cookies_cdp)
            dbg(f"Enviando {len(cookies_api)} cookies para a API session {session_id}")
            return enviar_cookies_api(session_id, cookies_api)

        def concluido(res, err):
            self._renovando = None
            self._vigia_token += 1

            if err:
                self._status(f"Erro ao capturar/enviar cookies: {err}")
                messagebox.showerror("Erro na renovação", str(err))
                return

            self._status(f"✓ Sessão '{nome}' renovada com sucesso!")
            messagebox.showinfo(
                "Sessão renovada",
                f"A sessão '{nome}' foi renovada com sucesso!\n"
                f"Os cookies foram enviados para o servidor.",
            )
            self._carregar()

        self._em_thread(capturar, concluido)

    def _cancelar_renovacao(self):
        self._vigia_token += 1
        self._renovando = None
        self._status("Renovação cancelada.")


# ── Main ──────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    dbg(f"Iniciando — MODO_WINDOWS={MODO_WINDOWS} DEBUG={DEBUG}")
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()