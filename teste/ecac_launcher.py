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

# ── Configuração ──────────────────────────────────────────────────────────────

API_BASE   = "http://192.168.4.175:3067"
API_SECRET = "naruto_ep_48_e_49"
URL_ECAC   = "https://cav.receita.fazenda.gov.br/ecac/#"
PORTA_CDP  = 9222
BASE_DIR   = Path(__file__).resolve().parent
PERFIL_DIR = BASE_DIR / "_chrome_profile_ecac"

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
]

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_ESPERA  = "#d68910"

# ── API ───────────────────────────────────────────────────────────────────────

def _headers():
    return {"x-api-secret": API_SECRET}

def listar_sessions() -> list[dict]:
    r = requests.get(f"{API_BASE}/api/ops/sessions", headers=_headers(), timeout=10)
    r.raise_for_status()
    return r.json().get("sessions", [])

def buscar_session(session_id) -> dict:
    r = requests.get(f"{API_BASE}/api/ops/sessions/{session_id}", headers=_headers(), timeout=15)
    if r.status_code == 503:
        data = r.json()
        raise RuntimeError(
            f"Sessão '{data.get('nome')}' existe mas não está ativa.\n"
            f"Aguarde o operador renová-la."
        )
    r.raise_for_status()
    return r.json()

# ── Chrome ────────────────────────────────────────────────────────────────────

def encontrar_chrome() -> str:
    for c in CHROME_PATHS:
        if os.path.exists(c):
            return c
    raise RuntimeError(
        "Chrome não encontrado.\n"
        "Instale o Google Chrome e tente novamente."
    )

def aguardar_chrome(porta: int, tentativas: int = 30, intervalo: float = 0.5) -> bool:
    url = f"http://localhost:{porta}/json"
    for _ in range(tentativas):
        try:
            if requests.get(url, timeout=2).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(intervalo)
    return False

def converter_cookies(cookies_raw: list) -> list[dict]:
    resultado = []
    for c in cookies_raw:
        cookie = {
            "name":     c["nome"],
            "value":    c["valor"],
            "domain":   c["dominio"],
            "path":     c["path"],
            "httpOnly": c["http_only"],
            "secure":   c["secure"],
            "sameSite": c.get("samesite"),
        }
        if c.get("expira"):
            cookie["expires"] = datetime.fromisoformat(c["expira"]).timestamp()
        resultado.append(cookie)
    return resultado

def abrir_ecac(cookies_raw: list):
    """Fecha Chrome anterior, abre um novo com perfil dedicado e injeta os cookies."""
    from playwright.sync_api import sync_playwright

    # Fecha Chrome anterior
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    time.sleep(2)

    # Limpa perfil dedicado
    if PERFIL_DIR.exists():
        shutil.rmtree(PERFIL_DIR, ignore_errors=True)

    # Abre Chrome
    chrome = encontrar_chrome()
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

    # Injeta cookies
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://localhost:{PORTA_CDP}")
        context = browser.contexts[0]
        context.add_cookies(converter_cookies(cookies_raw))

        page = context.pages[0]
        page.reload(wait_until="domcontentloaded", timeout=60_000)

        url_final = page.url
        expirada  = "login" in url_final.lower()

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
        ctk.CTkLabel(topo, text="eCAC — Acesso Rápido",
                     font=ctk.CTkFont(size=18, weight="bold")).pack(side="left")
        ctk.CTkButton(topo, text="↻ Atualizar", width=100,
                      command=self._carregar).pack(side="right")

        # Lista
        self._frame_lista = ctk.CTkScrollableFrame(self)
        self._frame_lista.pack(fill="both", expand=True, padx=16, pady=8)

        # Status
        self._lbl_status = ctk.CTkLabel(self, text="Carregando...",
                                        anchor="w", font=ctk.CTkFont(size=12))
        self._lbl_status.pack(fill="x", padx=18, pady=(0, 10))

        self._carregar()

    def _status(self, texto: str):
        self._lbl_status.configure(text=texto)

    def _carregar(self):
        self._status("Buscando sessões...")
        for w in self._frame_lista.winfo_children():
            w.destroy()

        def buscar():
            try:
                return listar_sessions(), None
            except Exception as e:
                return None, e

        def exibir(resultado, erro):
            if erro:
                self._status(f"Erro ao conectar na API: {erro}")
                ctk.CTkLabel(self._frame_lista,
                             text=f"Não foi possível conectar em {API_BASE}.\n{erro}",
                             text_color=COR_INATIVA).pack(pady=20)
                return

            sessions, _ = resultado
            if not sessions:
                self._status("Nenhuma sessão encontrada.")
                return

            ativas = sum(1 for s in sessions if s.get("status") == "active")
            self._status(f"{ativas}/{len(sessions)} sessões ativas  ·  "
                         f"atualizado {datetime.now():%H:%M:%S}")
            for s in sessions:
                self._criar_card(s)

        threading.Thread(target=lambda: self.after(0, lambda: exibir(*buscar())),
                         daemon=True).start()

    def _criar_card(self, s: dict):
        ativa  = s.get("status") == "active"
        cor    = COR_ATIVA if ativa else COR_INATIVA
        texto  = "● Ativa" if ativa else "● Inativa"

        card = ctk.CTkFrame(self._frame_lista)
        card.pack(fill="x", padx=4, pady=4)
        card.grid_columnconfigure(1, weight=1)

        # Status dot
        ctk.CTkLabel(card, text=texto, text_color=cor,
                     font=ctk.CTkFont(weight="bold"), width=80).grid(
            row=0, column=0, padx=(12, 4), pady=(10, 2), sticky="w")

        # Nome + CNPJ
        info = ctk.CTkFrame(card, fg_color="transparent")
        info.grid(row=0, column=1, padx=4, pady=(10, 2), sticky="w")
        ctk.CTkLabel(info, text=s.get("nome") or "—",
                     font=ctk.CTkFont(weight="bold")).pack(anchor="w")
        cnpj = s.get("cnpj") or ""
        if cnpj:
            ctk.CTkLabel(info, text=f"CNPJ {cnpj}",
                         font=ctk.CTkFont(size=11), text_color="gray60").pack(anchor="w")

        # Datas
        datas = ctk.CTkFrame(card, fg_color="transparent")
        datas.grid(row=0, column=2, padx=(4, 12), pady=(10, 2), sticky="e")
        ctk.CTkLabel(datas, text=f"Login: {formatar_data(s.get('logged_in_at'))}",
                     font=ctk.CTkFont(size=11), text_color="gray60").pack(anchor="e")
        ctk.CTkLabel(datas, text=f"Uso:   {formatar_data(s.get('last_used_at'))}",
                     font=ctk.CTkFont(size=11), text_color="gray60").pack(anchor="e")

        # Erro (se inativa)
        erro = s.get("error_message")
        if erro and not ativa:
            ctk.CTkLabel(card, text=erro, text_color=COR_INATIVA,
                         font=ctk.CTkFont(size=11), wraplength=560, justify="left").grid(
                row=1, column=0, columnspan=3, padx=12, pady=(0, 4), sticky="w")

        # Botão
        btn = ctk.CTkButton(
            card,
            text="Abrir no Chrome" if ativa else "Indisponível",
            width=140,
            fg_color=COR_ATIVA if ativa else "gray40",
            hover_color="#24804a" if ativa else "gray40",
            state="normal" if ativa else "disabled",
            command=lambda sid=s.get("id"), nome=s.get("nome"): self._abrir(sid, nome),
        )
        btn.grid(row=0, column=3, padx=(4, 12), pady=10)

    def _abrir(self, session_id, nome: str):
        if self._abrindo:
            return
        self._abrindo = True
        self._status(f"Buscando cookies de '{nome}'...")

        def trabalho():
            try:
                data     = buscar_session(session_id)
                cookies  = data.get("cookies", [])
                processo, url_final, expirada = abrir_ecac(cookies)
                return url_final, expirada, None
            except Exception as e:
                return None, None, e

        def concluir(url_final, expirada, erro):
            self._abrindo = False
            if erro:
                self._status(f"Erro: {erro}")
                messagebox.showerror("Erro ao abrir", str(erro))
                return
            if expirada:
                self._status(f"⚠ Sessão '{nome}' expirada — redirecionou para login.")
                messagebox.showwarning("Sessão expirada",
                                       f"A sessão '{nome}' expirou.\n"
                                       f"Avise o operador para renová-la.")
            else:
                self._status(f"✓ Chrome aberto com a sessão '{nome}' — {url_final}")

        def rodar():
            res = trabalho()
            self.after(0, lambda: concluir(*res))

        threading.Thread(target=rodar, daemon=True).start()


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    App().mainloop()