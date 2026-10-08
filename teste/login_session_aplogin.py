"""
biscoitos_api.py
================
Abre o Chrome com os cookies da sessão buscados via API do eCAC Session Manager.
"""

import json
import os
import shutil
import subprocess
import time
import requests
from datetime import datetime
from pathlib import Path

# =============================================================================
# CONFIGURAÇÃO — edite aqui
# =============================================================================

API_BASE_URL = "http://192.168.4.175:3067"   # IP da VM onde roda a API
SESSION_ID   = 3                             # ID da sessão a usar
URL_DESTINO  = "https://cav.receita.fazenda.gov.br/ecac/#"
PORTA        = 9222
API_SECRET   = "naruto_ep_48_e_49"

# =============================================================================

BASE_DIR   = Path(__file__).resolve().parent
PERFIL_DIR = BASE_DIR / "_chrome_profile_ecac"

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
]


# =============================================================================
# Funções reutilizáveis
# =============================================================================

def buscar_cookies_api(api_base: str, session_id: int, api_secret: str = "naruto_ep_48_e_49") -> list[dict]:
    """Busca os cookies de uma sessão na API. Levanta RuntimeError se indisponível."""
    url = f"{api_base}/api/sessions/{session_id}"
    print(f"[API] GET {url}")

    resp = requests.get(url, timeout=10, headers={"x-api-secret": api_secret})

    if resp.status_code == 202:
        data = resp.json()
        raise RuntimeError(
            f"[API] Sessão {session_id} não está ativa ainda "
            f"(status: {data.get('status')} — {data.get('message')})"
        )

    if not resp.ok:
        raise RuntimeError(f"[API] Erro {resp.status_code}: {resp.text}")

    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"[API] Resposta negativa: {data}")

    cookies = data.get("cookies", [])
    print(f"[API] {len(cookies)} cookies recebidos para sessão '{data.get('nome')}'.")
    return cookies


def converter_cookies(cookies_raw: list) -> list[dict]:
    """Converte do formato da API para o formato do Playwright."""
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
    raise RuntimeError("Chrome não encontrado em nenhum caminho padrão.")


def aguardar_chrome(porta: int, tentativas: int = 10, intervalo: float = 0.5) -> bool:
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


def abrir_chrome_com_sessao(
    api_base: str,
    session_id: int,
    api_secret: str = "naruto_ep_48_e_49",
    url_destino: str = URL_DESTINO,
    porta: int = PORTA,
):
    """
    Busca os cookies da sessão na API, abre o Chrome e injeta os cookies.

    Parâmetros
    ----------
    api_base   : URL base da API, ex: "http://192.168.1.50:3067"
    session_id : ID da sessão a usar
    url_destino: URL que o Chrome abrirá
    porta      : porta CDP do Chrome
    """
    from playwright.sync_api import sync_playwright

    # 1. Busca cookies na API
    cookies_raw = buscar_cookies_api(api_base, session_id, api_secret)
    cookies_pw  = converter_cookies(cookies_raw)

    # 2. Fecha Chrome anterior
    print("[1] Fechando Chrome...")
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    time.sleep(2)

    # 3. Limpa perfil dedicado
    if PERFIL_DIR.exists():
        shutil.rmtree(PERFIL_DIR, ignore_errors=True)
        print(f"[✓] Perfil limpo: {PERFIL_DIR}")

    # 4. Abre Chrome
    chrome = encontrar_chrome()
    print(f"[2] Abrindo Chrome: {chrome}")
    processo = subprocess.Popen(
        [
            chrome,
            url_destino,
            f"--remote-debugging-port={porta}",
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

    if not aguardar_chrome(porta):
        raise RuntimeError("Chrome não respondeu.")

    # 5. Injeta cookies
    print("[3] Injetando cookies via CDP...")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://localhost:{porta}")
        context = browser.contexts[0]
        context.add_cookies(cookies_pw)
        print(f"[✓] {len(cookies_pw)} cookies injetados.")

        page = context.pages[0]
        print("[4] Recarregando página...")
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


# =============================================================================
# Entry point
# =============================================================================

if __name__ == "__main__":
    abrir_chrome_com_sessao(
        api_base=API_BASE_URL,
        session_id=SESSION_ID,
    )