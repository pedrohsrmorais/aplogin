"""
biscoitos_lnx.py
================
Lê os cookies do biscoitos.json, abre o Chrome e injeta os cookies.
Versão Linux.
"""

import json
import os
import shutil
import subprocess
import time
import requests
from datetime import datetime
from pathlib import Path

# ── Configuração ──────────────────────────────────────────────────────────────

ARQUIVO     = Path(__file__).resolve().parent / "biscoitos.json"
URL_DESTINO = "https://cav.receita.fazenda.gov.br/ecac/#"
PORTA       = 9222
BASE_DIR    = Path(__file__).resolve().parent
PERFIL_DIR  = BASE_DIR / "_chrome_profile_ecac"

CHROME_PATHS = [
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/snap/bin/chromium",
]

# ── Carrega biscoitos.json ────────────────────────────────────────────────────

if not ARQUIVO.exists():
    raise FileNotFoundError(f"Arquivo '{ARQUIVO}' não encontrado.")

dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))


# ── Helpers ───────────────────────────────────────────────────────────────────

def converter_cookies(cookies_raw: list) -> list:
    cookies = []
    for c in cookies_raw:
        cookie = {
            "name":     c["nome"],
            "value":    c["valor"],
            "domain":   c["dominio"],
            "path":     c["path"],
            "httpOnly": c["http_only"],
            "secure":   c["secure"],
            "sameSite": c["samesite"],
        }
        if c.get("expira"):
            cookie["expires"] = datetime.fromisoformat(c["expira"]).timestamp()
        cookies.append(cookie)
    return cookies


def encontrar_chrome() -> str:
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    raise RuntimeError(
        "Chrome não encontrado. Instale com:\n"
        "  sudo apt install chromium-browser\n"
        "  ou: sudo apt install google-chrome-stable"
    )


def aguardar_chrome(porta: int, tentativas: int = 20, intervalo: float = 0.5) -> bool:
    url = f"http://localhost:{porta}/json"
    for i in range(tentativas):
        try:
            r = requests.get(url, timeout=2)
            if r.status_code == 200:
                print(f"[✓] Chrome pronto ({i + 1} tentativas).")
                return True
        except Exception:
            print(f"[...] Aguardando Chrome ({i + 1}/{tentativas})...")
            time.sleep(intervalo)
    return False


# ── Main ──────────────────────────────────────────────────────────────────────

# 1. Fecha Chrome
print("[1] Fechando Chrome...")
subprocess.run(["pkill", "-f", "google-chrome"], capture_output=True)
subprocess.run(["pkill", "-f", "chromium"],      capture_output=True)
time.sleep(2)
print("[✓] Chrome fechado.")

# 2. Limpa perfil dedicado
if PERFIL_DIR.exists():
    shutil.rmtree(PERFIL_DIR, ignore_errors=True)
    print(f"[✓] Perfil limpo: {PERFIL_DIR}")

# 3. Abre Chrome
chrome = encontrar_chrome()
print(f"[2] Abrindo Chrome: {chrome}")

processo = subprocess.Popen(
    [
        chrome,
        URL_DESTINO,
        f"--remote-debugging-port={PORTA}",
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

# 4. Aguarda Chrome subir
if not aguardar_chrome(PORTA):
    raise RuntimeError("Chrome não respondeu. Verifique se outro Chrome está rodando.")

# 5. Injeta cookies via CDP + Playwright
from playwright.sync_api import sync_playwright

print("[3] Conectando via CDP e injetando cookies...")

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp(f"http://localhost:{PORTA}")
    context = browser.contexts[0]

    cookies = converter_cookies(dados["cookies"])
    context.add_cookies(cookies)
    print(f"[✓] {len(cookies)} cookies injetados.")

    page = context.pages[0]
    print("[4] Recarregando página com cookies...")
    page.reload(wait_until="domcontentloaded", timeout=60_000)

    print(f"[✓] URL final: {page.url}")

    if "login" in page.url.lower():
        print("[!] Sessão expirada — redirecionado para login.")
    else:
        print("[OK] Logado com sucesso!")

# 6. Mantém Chrome aberto
print("\nChrome aberto. Feche o Chrome ou CTRL+C para encerrar.")
try:
    while processo.poll() is None:
        time.sleep(1)
except KeyboardInterrupt:
    print("\nEncerrando...")
    processo.terminate()