"""
abre_ecac.py
============
Abre o Chrome com os cookies da sessão lidos do biscoitos.json
e injeta via Playwright/CDP para autenticar no eCAC.

Uso: coloque biscoitos.json na mesma pasta do .exe e execute.
"""

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path


# =============================================================================
# CONFIGURAÇÃO
# =============================================================================

URL_DESTINO = "https://cav.receita.fazenda.gov.br/ecac/#"
PORTA       = 9222

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
]


# =============================================================================
# Utilitários
# =============================================================================

def diretorio_exe() -> Path:
    """Retorna o diretório do executável (ou do script em modo dev)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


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
        "Chrome não encontrado.\n"
        "Instale o Google Chrome ou coloque o caminho correto em CHROME_PATHS."
    )


def aguardar_chrome(porta: int, tentativas: int = 20, intervalo: float = 0.5) -> bool:
    import urllib.request
    url = f"http://localhost:{porta}/json"
    for i in range(tentativas):
        try:
            with urllib.request.urlopen(url, timeout=2):
                print(f"[✓] Chrome pronto ({i + 1} tentativa(s)).")
                return True
        except Exception:
            print(f"[...] Aguardando Chrome ({i + 1}/{tentativas})...")
            time.sleep(intervalo)
    return False


# =============================================================================
# Fluxo principal
# =============================================================================

def main():
    base_dir   = diretorio_exe()
    arquivo    = base_dir / "biscoitos.json"
    perfil_dir = base_dir / "_chrome_profile_ecac"

    # 0. Verifica biscoitos.json
    if not arquivo.exists():
        print(f"[ERRO] Arquivo '{arquivo}' não encontrado.")
        print("       Coloque o biscoitos.json na mesma pasta do executável.")
        input("\nPressione Enter para sair...")
        sys.exit(1)

    print(f"[✓] Lendo cookies de: {arquivo}")
    dados = json.loads(arquivo.read_text(encoding="utf-8"))
    cookies_raw = dados.get("cookies", [])
    if not cookies_raw:
        print("[ERRO] Nenhum cookie encontrado no arquivo.")
        input("\nPressione Enter para sair...")
        sys.exit(1)

    print(f"[✓] {len(cookies_raw)} cookies carregados.")

    # 1. Fecha Chrome em execução
    print("\n[1] Fechando Chrome existente...")
    subprocess.run(["taskkill", "/F", "/IM", "chrome.exe"], capture_output=True)
    time.sleep(2)
    print("[✓] Chrome fechado.")

    # 2. Limpa perfil dedicado
    if perfil_dir.exists():
        shutil.rmtree(perfil_dir, ignore_errors=True)
        print(f"[✓] Perfil limpo: {perfil_dir}")

    # 3. Abre Chrome
    chrome = encontrar_chrome()
    print(f"\n[2] Abrindo Chrome:\n    {chrome}")

    processo = subprocess.Popen(
        [
            chrome,
            URL_DESTINO,
            f"--remote-debugging-port={PORTA}",
            f"--user-data-dir={perfil_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--start-maximized",
            "--remote-allow-origins=*",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # 4. Aguarda Chrome estar pronto
    if not aguardar_chrome(PORTA):
        print("[ERRO] Chrome não respondeu na porta de debug.")
        print("       Verifique se outro Chrome já está aberto com debug.")
        input("\nPressione Enter para sair...")
        sys.exit(1)

    # 5. Injeta cookies via Playwright/CDP
    from playwright.sync_api import sync_playwright

    print("\n[3] Conectando via CDP e injetando cookies...")
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://localhost:{PORTA}")
        context = browser.contexts[0]

        cookies_pw = converter_cookies(cookies_raw)
        context.add_cookies(cookies_pw)
        print(f"[✓] {len(cookies_pw)} cookies injetados.")

        page = context.pages[0]
        print("[4] Recarregando página com cookies...")
        page.reload(wait_until="domcontentloaded", timeout=60_000)

        url_final = page.url
        print(f"[✓] URL final: {url_final}")

        if "login" in url_final.lower():
            print("\n[!] ATENÇÃO: Sessão expirada — redirecionado para login.")
            print("    Atualize o biscoitos.json com cookies válidos.")
        else:
            print("\n[OK] ✓ Logado com sucesso no eCAC!")

    # 6. Mantém Chrome aberto
    print("\nChrome aberto. Feche o Chrome ou pressione CTRL+C aqui para encerrar.")
    try:
        while processo.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nEncerrando...")
        processo.terminate()


if __name__ == "__main__":
    main()