"""
captura_manual.py
=================
Modo guiado: o usuário faz o login manualmente no Chrome,
depois o script captura os cookies e salva na session correspondente.

Fluxo:
    1. Abre o Chrome na página de login do eCAC (opcional)
    2. Usuário faz o login manualmente com o certificado desejado
    3. O script detecta sozinho quando a URL chega em cav.receita.fazenda.gov.br/ecac
       (= login feito, cookies prontos) — ENTER força a captura antes disso
    4. Captura os cookies via CDP/Playwright
    5. Salva no sessions/<id>.json e marca como active

Uso:
    python captura_manual.py --id 1
    python captura_manual.py --id 1 --sem-chrome   # não abre o Chrome automaticamente
"""

import argparse
import json
import logging
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

# ── Configuração ──────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
LOGS_DIR     = Path(__file__).parent / "logs"

LOGS_DIR.mkdir(exist_ok=True)
SESSIONS_DIR.mkdir(exist_ok=True)

CDP_PORT = 9222
CDP_URL  = f"http://localhost:{CDP_PORT}"
URL_LOGIN = "https://cav.receita.fazenda.gov.br/autenticacao/login"

# Login concluído = Chrome chegou em https://cav.receita.fazenda.gov.br/ecac...
HOST_ECAC    = "cav.receita.fazenda.gov.br"
PREFIXO_ECAC = "/ecac"
ESPERA_POS_LOGIN_S = 3   # deixa o portal terminar de gravar os cookies

CHROME_USER_DATA_DIR = str(Path(__file__).parent / "_chrome_profile_ecac")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    # Linux
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    # macOS
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

MAPA_CERTIFICADOS = {
    1: "Studio Audit",
    2: "Studio Agro",
    3: "Studio Varejo",
    4: "Braga Monteiro",
    5: "SpaceW",
    6: "Studio Bank",
    7: "Alianca",
    8: "Audit Tecnologia",
    9: "Studio Store",
}

# ── Logger ────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / "captura_manual.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("captura_manual")


# ── Helpers ───────────────────────────────────────────────────────────────────

def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def login_concluido(url: str | None) -> bool:
    """True quando a URL está no portal do eCAC (caminho /ecac) — login feito."""
    if not url:
        return False
    partes = urlparse(url)
    return (partes.hostname or "").lower() == HOST_ECAC and \
        partes.path.lower().startswith(PREFIXO_ECAC)


def url_atual_chrome() -> str | None:
    """URL da primeira aba http(s) do Chrome aberto com a porta de debug."""
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json", timeout=3) as r:
            abas = json.loads(r.read())
    except Exception:
        return None
    for aba in abas:
        if aba.get("type") == "page" and aba.get("url", "").startswith("http"):
            return aba["url"]
    return None


def cookie_header(cookies: list[dict] | None) -> str:
    """Cookies do eCAC no formato do header HTTP 'Cookie' (nome=valor; ...)."""
    return "; ".join(
        f"{c['nome']}={c['valor']}"
        for c in cookies or []
        if HOST_ECAC.endswith((c.get("dominio") or "").lstrip("."))
    )


def encontrar_chrome() -> str | None:
    import os
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    return None


def abrir_chrome():
    import subprocess, shutil, os

    chrome = encontrar_chrome()
    if not chrome:
        logger.warning("[CHROME] Executável não encontrado — abra o Chrome manualmente.")
        return

    # Limpa perfil dedicado para sessão limpa
    perfil = Path(CHROME_USER_DATA_DIR)
    if perfil.exists():
        shutil.rmtree(perfil, ignore_errors=True)
        logger.info(f"[CHROME] Perfil limpo: {perfil}")

    # Fecha instâncias anteriores
    import subprocess
    for proc in ("chrome.exe", "chromium.exe"):
        subprocess.run(f"taskkill /F /IM {proc}", shell=True, capture_output=True)
    subprocess.run("pkill -f 'Google Chrome'", shell=True, capture_output=True)
    subprocess.run("pkill -f chromium", shell=True, capture_output=True)
    time.sleep(2)

    flags = [
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={CHROME_USER_DATA_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-popup-blocking",
        "--start-maximized",
        "--remote-allow-origins=*",
    ]

    logger.info(f"[CHROME] Abrindo: {chrome}")
    subprocess.Popen([chrome, URL_LOGIN, *flags],
                     stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL)
    time.sleep(3)
    logger.info("[CHROME] Chrome aberto. Faça o login manualmente.")


def extrair_cookies() -> list[dict]:
    """Conecta ao Chrome via CDP e extrai todos os cookies."""
    cookies_raw = []

    with sync_playwright() as pw:
        logger.info(f"[COOKIES] Conectando ao Chrome via CDP ({CDP_URL})...")
        browser = pw.chromium.connect_over_cdp(CDP_URL)

        for context in browser.contexts:
            for c in context.cookies():
                expires = c.get("expires", -1)
                cookies_raw.append({
                    "nome":      c["name"],
                    "valor":     c["value"],
                    "dominio":   c["domain"],
                    "path":      c.get("path", "/"),
                    "http_only": c.get("httpOnly", False),
                    "secure":    c.get("secure", False),
                    "samesite":  c.get("sameSite"),
                    "expira":    (
                        datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
                        if expires and expires > 0 else None
                    ),
                })

        browser.close()

    logger.info(f"[COOKIES] {len(cookies_raw)} cookies extraídos.")
    return cookies_raw


def salvar_session(session_id: int, cookies: list[dict]):
    """Salva os cookies no arquivo de session e marca como active."""
    path = SESSIONS_DIR / f"{session_id}.json"

    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        # Cria estrutura mínima se o arquivo não existir
        data = {
            "id":              session_id,
            "nome":            MAPA_CERTIFICADOS.get(session_id, f"Session {session_id}"),
            "posicao_windows": session_id,
            "created_at":      agora_iso(),
        }

    agora = agora_iso()
    data.update({
        "status":           "active",
        "logged_in_at":     agora,
        "last_verified_at": agora,
        "error_message":    None,
        "cookies":          cookies,
        "total_cookies":    len(cookies),
    })

    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"[SESSION] Salvo em {path} | {len(cookies)} cookies | status: active")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Captura manual de cookies do eCAC")
    parser.add_argument(
        "--id",
        type=int,
        required=True,
        help="ID da session a salvar (1–9)",
    )
    parser.add_argument(
        "--sem-chrome",
        action="store_true",
        help="Não abre o Chrome automaticamente (você já abriu manualmente)",
    )
    args = parser.parse_args()

    session_id = args.id
    nome = MAPA_CERTIFICADOS.get(session_id, f"Session {session_id}")

    print()
    print("=" * 55)
    print(f"  captura_manual.py  |  Session {session_id} — {nome}")
    print("=" * 55)

    # 1. Abre o Chrome (opcional)
    if not args.sem_chrome:
        print("\n[1] Abrindo Chrome na página de login do eCAC...")
        abrir_chrome()
    else:
        print("\n[1] Modo --sem-chrome: Chrome não foi aberto pelo script.")

    # 2. Aguarda login manual — detecta sozinho a chegada em /ecac
    import threading
    enter = threading.Event()
    threading.Thread(target=lambda: (input(), enter.set()), daemon=True).start()

    print()
    print("─" * 55)
    print(f"  Faça o login com o certificado: {nome}")
    print("  A captura é automática quando o Chrome chegar no portal (/ecac).")
    print("  (ENTER captura na hora, sem esperar a detecção)")
    print("─" * 55)

    while not enter.is_set():
        url = url_atual_chrome()
        if login_concluido(url):
            logger.info(f"[LOGIN] Portal eCAC detectado: {url}")
            break
        time.sleep(2)

    # 3. Deixa o portal terminar de gravar os cookies
    time.sleep(ESPERA_POS_LOGIN_S)

    # 4. Captura cookies
    try:
        cookies = extrair_cookies()
    except Exception as e:
        logger.error(f"[ERRO] Falha ao capturar cookies: {e}")
        print(f"\n[ERRO] {e}")
        print("Verifique se o Chrome está aberto com --remote-debugging-port=9222")
        sys.exit(1)

    if not cookies:
        print("\n[ERRO] Nenhum cookie capturado. Verifique se o login foi concluído.")
        sys.exit(1)

    # 5. Salva session
    salvar_session(session_id, cookies)

    print()
    print("=" * 55)
    print(f"  ✓ Session {session_id} ({nome}) salva com sucesso!")
    print(f"  ✓ {len(cookies)} cookies capturados.")
    print("=" * 55)
    print()


if __name__ == "__main__":
    main()