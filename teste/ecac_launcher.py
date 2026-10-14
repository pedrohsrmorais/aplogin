"""
ecac_launcher.py
================
App para o time abrir o eCAC com a sessão ativa do servidor.
Busca as sessions via API ops/, exibe numa janela customtkinter,
e ao clicar abre o Chrome local com os cookies injetados via Playwright.
"""

import os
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
# FLAG DE AMBIENTE — muda aqui antes de compilar
# ══════════════════════════════════════════════════════════════════════════════
MODO_WINDOWS = False   # False = Linux (dev) | True = Windows (produção)
DEBUG        = True    # False = sem prints de debug (use False ao compilar)
# ══════════════════════════════════════════════════════════════════════════════

def dbg(msg: str):
    """Print de debug — silenciado quando DEBUG=False."""
    if DEBUG:
        print(f"[DBG] {msg}")

# ── Configuração ──────────────────────────────────────────────────────────────

API_BASE   = "http://192.168.4.175:3067"
API_SECRET = "naruto_ep_48_e_49"
URL_ECAC   = "https://cav.receita.fazenda.gov.br/ecac/#"
PORTA_CDP  = 9222
BASE_DIR   = Path(__file__).resolve().parent
PERFIL_DIR = BASE_DIR / "_chrome_profile_ecac"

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

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_ESPERA  = "#d68910"

# Mapeamento de sameSite para o formato que o Playwright aceita
# O JSON da API pode trazer null, "Lax", "None", "Strict" — todos precisam
# ser normalizados para exatamente um desses três valores com capital.
SAMESITE_MAP = {
    "strict":         "Strict",
    "lax":            "Lax",
    "none":           "None",
    "no_restriction": "None",   # Chrome interno às vezes usa isso
    "unspecified":    "Lax",    # fallback conservador
}

# ── API ───────────────────────────────────────────────────────────────────────

def _headers():
    return {"x-api-secret": API_SECRET}

def listar_sessions() -> list[dict]:
    dbg(f"GET {API_BASE}/api/ops/sessions")
    r = requests.get(f"{API_BASE}/api/ops/sessions", headers=_headers(), timeout=10)
    r.raise_for_status()
    data = r.json()
    sessions = data.get("sessions", [])
    dbg(f"listar_sessions → {len(sessions)} sessões recebidas")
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
            f"Aguarde o operador renová-la."
        )
    r.raise_for_status()
    data = r.json()
    dbg(f"buscar_session({session_id}) → status={data.get('status')} "
        f"total_cookies={data.get('total_cookies')}")
    return data

# ── Chrome ────────────────────────────────────────────────────────────────────

def encontrar_chrome() -> str:
    paths = CHROME_PATHS_WINDOWS if MODO_WINDOWS else CHROME_PATHS_LINUX
    for c in paths:
        if os.path.exists(c):
            dbg(f"Chrome encontrado: {c}")
            return c
    so = "Windows" if MODO_WINDOWS else "Linux"
    raise RuntimeError(
        f"Chrome não encontrado no {so}.\n"
        "Instale o Google Chrome e tente novamente."
    )

def fechar_chrome():
    """Fecha o Chrome de forma compatível com o SO atual."""
    if MODO_WINDOWS:
        dbg("Fechando Chrome via taskkill (Windows)")
        subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    else:
        dbg("Fechando Chrome via pkill (Linux)")
        subprocess.run(["pkill", "-f", "chrome"], capture_output=True)

def aguardar_chrome(porta: int, tentativas: int = 30, intervalo: float = 0.5) -> bool:
    url = f"http://localhost:{porta}/json"
    dbg(f"Aguardando Chrome em {url} ({tentativas} tentativas)...")
    for i in range(tentativas):
        try:
            if requests.get(url, timeout=2).status_code == 200:
                dbg(f"Chrome respondeu na tentativa {i+1}")
                return True
        except Exception:
            pass
        time.sleep(intervalo)
    dbg("Chrome não respondeu após todas as tentativas")
    return False

def converter_cookies(cookies_raw: list) -> list[dict]:
    """
    Converte cookies do formato da API para o formato do Playwright.

    Campos da API:
        nome, valor, dominio, path, http_only, secure, samesite, expira

    Campos do Playwright:
        name, value, domain, path, httpOnly, secure, sameSite, expires
    """
    resultado = []
    for i, c in enumerate(cookies_raw):
        # Normaliza sameSite: null → "Lax", valores em minúsculo → capitalizado
        samesite_raw = c.get("samesite")
        if samesite_raw is None:
            samesite = "Lax"
        else:
            samesite = SAMESITE_MAP.get(samesite_raw.lower(), "Lax")

        cookie = {
            "name":     c["nome"],
            "value":    c["valor"],
            "domain":   c["dominio"],
            "path":     c["path"],
            "httpOnly": bool(c.get("http_only", False)),
            "secure":   bool(c.get("secure", False)),
            "sameSite": samesite,
        }

        # expires: converte ISO → timestamp UNIX (float)
        expira = c.get("expira")
        if expira:
            try:
                cookie["expires"] = datetime.fromisoformat(
                    expira.replace("Z", "+00:00")
                ).timestamp()
            except ValueError:
                dbg(f"Cookie [{i}] '{c['nome']}': expira inválido → {expira!r} (ignorado)")

        dbg(f"Cookie [{i}] nome={c['nome']!r} dominio={c['dominio']!r} "
            f"sameSite={samesite!r} (raw={samesite_raw!r})")
        resultado.append(cookie)

    dbg(f"converter_cookies → {len(resultado)} cookies convertidos")
    return resultado

def abrir_ecac(cookies_raw: list):
    """Fecha Chrome anterior, abre um novo com perfil dedicado e injeta os cookies."""
    from playwright.sync_api import sync_playwright

    dbg(f"abrir_ecac: {len(cookies_raw)} cookies recebidos")

    # Fecha Chrome anterior (compatível com SO)
    fechar_chrome()
    time.sleep(2)

    # Limpa perfil dedicado
    if PERFIL_DIR.exists():
        dbg(f"Removendo perfil antigo: {PERFIL_DIR}")
        shutil.rmtree(PERFIL_DIR, ignore_errors=True)

    # Abre Chrome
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

    # Converte e injeta cookies
    cookies_playwright = converter_cookies(cookies_raw)

    with sync_playwright() as p:
        dbg(f"Conectando ao Chrome CDP em localhost:{PORTA_CDP}")
        browser = p.chromium.connect_over_cdp(f"http://localhost:{PORTA_CDP}")
        context = browser.contexts[0]

        dbg(f"Injetando {len(cookies_playwright)} cookies...")
        context.add_cookies(cookies_playwright)

        page = context.pages[0]
        dbg("Recarregando página...")
        page.reload(wait_until="domcontentloaded", timeout=60_000)

        url_final = page.url
        expirada  = "login" in url_final.lower()
        dbg(f"URL final: {url_final} | expirada={expirada}")

    return processo, url_final, expirada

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

class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("eCAC — Acesso Rápido")
        self.geometry("720x480")
        self.minsize(600, 360)
        self._abrindo = False

        # Topo
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=16, pady=(14, 4))

        titulo = ctk.CTkFrame(topo, fg_color="transparent")
        titulo.pack(side="left")
        ctk.CTkLabel(
            titulo,
            text="eCAC — Acesso Rápido",
            font=ctk.CTkFont(size=18, weight="bold"),
        ).pack(side="left")

        # Badge SO
        cor_badge   = "#1a6aad" if MODO_WINDOWS else "#6b3fa0"
        texto_badge = "🪟 Windows" if MODO_WINDOWS else "🐧 Linux"
        ctk.CTkLabel(
            titulo,
            text=texto_badge,
            font=ctk.CTkFont(size=11),
            text_color="white",
            fg_color=cor_badge,
            corner_radius=6,
            padx=8,
            pady=2,
        ).pack(side="left", padx=(10, 0))

        # Badge DEBUG
        if DEBUG:
            ctk.CTkLabel(
                titulo,
                text="🐛 DEBUG",
                font=ctk.CTkFont(size=11),
                text_color="white",
                fg_color="#b7791f",
                corner_radius=6,
                padx=8,
                pady=2,
            ).pack(side="left", padx=(6, 0))

        ctk.CTkButton(topo, text="↻ Atualizar", width=100,
                      command=self._carregar).pack(side="right")

        # Lista scrollável
        self._frame_lista = ctk.CTkScrollableFrame(self)
        self._frame_lista.pack(fill="both", expand=True, padx=16, pady=8)

        # Status bar
        self._lbl_status = ctk.CTkLabel(
            self, text="Carregando...", anchor="w", font=ctk.CTkFont(size=12)
        )
        self._lbl_status.pack(fill="x", padx=18, pady=(0, 10))

        self._carregar()

    def _status(self, texto: str):
        dbg(f"status → {texto}")
        self._lbl_status.configure(text=texto)

    def _carregar(self):
        self._status("Buscando sessões...")
        for w in self._frame_lista.winfo_children():
            w.destroy()

        def buscar():
            try:
                return listar_sessions(), None
            except Exception as e:
                dbg(f"Erro em listar_sessions: {e}")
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

    def _criar_card(self, s: dict):
        ativa = s.get("status") == "active"
        cor   = COR_ATIVA if ativa else COR_INATIVA
        texto = "● Ativa" if ativa else "● Inativa"

        card = ctk.CTkFrame(self._frame_lista)
        card.pack(fill="x", padx=4, pady=4)
        card.grid_columnconfigure(1, weight=1)

        # Status dot
        ctk.CTkLabel(
            card, text=texto, text_color=cor,
            font=ctk.CTkFont(weight="bold"), width=80,
        ).grid(row=0, column=0, padx=(12, 4), pady=(10, 2), sticky="w")

        # Nome + CNPJ
        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, padx=4, pady=(10, 2), sticky="w")
        ctk.CTkLabel(
            info, text=s.get("nome") or "—",
            font=ctk.CTkFont(weight="bold"),
        ).pack(anchor="w")
        cnpj = s.get("cnpj") or ""
        if cnpj:
            ctk.CTkLabel(
                info, text=f"CNPJ {cnpj}",
                font=ctk.CTkFont(size=11), text_color="gray60",
            ).pack(anchor="w")

        # Datas
        datas = ctk.CTkFrame(card, fg_color="transparent")
        datas.grid(row=0, column=2, padx=(4, 12), pady=(10, 2), sticky="e")
        ctk.CTkLabel(
            datas, text=f"Login: {formatar_data(s.get('logged_in_at'))}",
            font=ctk.CTkFont(size=11), text_color="gray60",
        ).pack(anchor="e")
        ctk.CTkLabel(
            datas, text=f"Uso:   {formatar_data(s.get('last_used_at'))}",
            font=ctk.CTkFont(size=11), text_color="gray60",
        ).pack(anchor="e")

        # Mensagem de erro (se inativa)
        erro_msg = s.get("error_message")
        if erro_msg and not ativa:
            ctk.CTkLabel(
                card, text=erro_msg, text_color=COR_INATIVA,
                font=ctk.CTkFont(size=11), wraplength=560, justify="left",
            ).grid(row=1, column=0, columnspan=3, padx=12, pady=(0, 4), sticky="w")

        # Botão
        ctk.CTkButton(
            card,
            text="Abrir no Chrome" if ativa else "Indisponível",
            width=140,
            fg_color=COR_ATIVA if ativa else "gray40",
            hover_color="#24804a" if ativa else "gray40",
            state="normal" if ativa else "disabled",
            command=lambda sid=s.get("id"), nome=s.get("nome"): self._abrir(sid, nome),
        ).grid(row=0, column=3, padx=(4, 12), pady=10)

    def _abrir(self, session_id, nome: str):
        if self._abrindo:
            dbg("_abrir: já em andamento, ignorando clique")
            return
        self._abrindo = True
        self._status(f"Buscando cookies de '{nome}'...")

        def trabalho():
            try:
                data    = buscar_session(session_id)
                cookies = data.get("cookies", [])
                dbg(f"Cookies recebidos para '{nome}': {len(cookies)}")
                processo, url_final, expirada = abrir_ecac(cookies)
                return url_final, expirada, None
            except Exception as e:
                dbg(f"Erro em _abrir: {e}")
                return None, None, e

        def concluir(url_final, expirada, erro):
            self._abrindo = False
            if erro:
                self._status(f"Erro: {erro}")
                messagebox.showerror("Erro ao abrir", str(erro))
                return
            if expirada:
                self._status(f"⚠ Sessão '{nome}' expirada — redirecionou para login.")
                messagebox.showwarning(
                    "Sessão expirada",
                    f"A sessão '{nome}' expirou.\nAvise o operador para renová-la.",
                )
            else:
                self._status(f"✓ Chrome aberto com a sessão '{nome}' — {url_final}")

        def rodar():
            res = trabalho()
            self.after(0, lambda: concluir(*res))

        threading.Thread(target=rodar, daemon=True).start()


if __name__ == "__main__":
    dbg(f"Iniciando — MODO_WINDOWS={MODO_WINDOWS} DEBUG={DEBUG}")
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()