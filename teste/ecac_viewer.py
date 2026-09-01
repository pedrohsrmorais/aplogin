"""
ecac_viewer.py
==============
Consome a API de sessions, pega os cookies da session ativa
e abre o portal eCAC autenticado via Playwright (modo visível).

Uso:
    python ecac_viewer.py              # usa a primeira session ativa disponível
    python ecac_viewer.py --id 1       # usa a session de ID específico
    python ecac_viewer.py --id 1 --url https://cav.receita.fazenda.gov.br/
"""

import argparse
import sys
import time

import requests
from playwright.sync_api import sync_playwright

# =============================================================================
# CONFIGURAÇÃO — edite antes de rodar
# =============================================================================

API_BASE_URL = "https://full-animals-play.loca.lt/api"
API_SECRET   = "naruto_ep_48_e_49"

ECAC_URL     = "https://cav.receita.fazenda.gov.br/"

# =============================================================================
# Headers padrão da API
# =============================================================================

HEADERS = {
    "x-api-secret": API_SECRET,
    "Content-Type": "application/json",
}

# =============================================================================
# Funções de consumo da API
# =============================================================================

def buscar_session(session_id: int | None) -> dict:
    """
    Busca uma session ativa na API.
    - Se session_id for informado, busca pelo ID específico.
    - Caso contrário, pega a primeira ativa disponível.
    Faz polling automático se a session estiver sendo renovada (202).
    """
    if session_id:
        url = f"{API_BASE_URL}/sessions/{session_id}"
        descricao = f"session {session_id}"
    else:
        url = f"{API_BASE_URL}/sessions/ativa"
        descricao = "primeira session ativa"

    print(f"[API] Buscando {descricao}...")

    tentativas = 0
    max_tentativas = 20  # aguarda até ~100s se estiver renovando

    while tentativas < max_tentativas:
        try:
            resp = requests.get(url, headers=HEADERS, timeout=10)
        except requests.exceptions.ConnectionError:
            print(f"[API] ERRO: Não foi possível conectar em {API_BASE_URL}")
            print("[API] Verifique se a API está rodando e o IP/porta estão corretos.")
            sys.exit(1)

        if resp.status_code == 200:
            data = resp.json()
            print(f"[API] Session obtida: ID={data['id']} | Nome={data['nome']} | Cookies={data['total_cookies']}")
            return data

        if resp.status_code == 202:
            data = resp.json()
            print(f"[API] Session em renovação — aguardando 5s... ({data.get('message', '')})")
            time.sleep(5)
            tentativas += 1
            continue

        # Erro inesperado
        print(f"[API] Erro {resp.status_code}: {resp.text}")
        sys.exit(1)

    print("[API] Timeout aguardando renovação da session. Tente novamente em instantes.")
    sys.exit(1)


# =============================================================================
# Conversão de cookies para o formato Playwright
# =============================================================================

def converter_cookies(cookies: list) -> list:
    """
    Converte cookies do formato da API para o formato aceito pelo Playwright.
    """
    resultado = []
    for c in cookies:
        entry = {
            "name":   c.get("nome", ""),
            "value":  c.get("valor", ""),
            "domain": c.get("dominio", ""),
            "path":   c.get("path", "/"),
        }

        if c.get("http_only"):
            entry["httpOnly"] = True
        if c.get("secure"):
            entry["secure"] = True

        # sameSite aceito pelo Playwright: "Strict", "Lax", "None"
        samesite = c.get("samesite")
        if samesite in ("Strict", "Lax", "None"):
            entry["sameSite"] = samesite

        resultado.append(entry)

    print(f"[Playwright] {len(resultado)} cookies convertidos")
    return resultado


# =============================================================================
# Abertura do eCAC com Playwright
# =============================================================================

def abrir_ecac(cookies: list, url_destino: str):
    """
    Abre o browser Chromium em modo visível (headless=False),
    injeta os cookies e navega para o eCAC autenticado.
    """
    pw_cookies = converter_cookies(cookies)

    print(f"[Playwright] Abrindo browser em modo visível...")
    print(f"[Playwright] URL de destino: {url_destino}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=False,
            args=[
                "--start-maximized",
                "--disable-blink-features=AutomationControlled",
            ],
        )

        context = browser.new_context(
            viewport=None,  # usa o tamanho máximo definido pelo --start-maximized
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )

        # Injeta os cookies antes de navegar
        context.add_cookies(pw_cookies)
        print("[Playwright] Cookies injetados no contexto")

        page = context.new_page()

        print(f"[Playwright] Navegando para {url_destino}...")
        try:
            page.goto(url_destino, wait_until="domcontentloaded", timeout=30_000)
        except Exception as e:
            print(f"[Playwright] Aviso ao navegar: {e}")

        url_final = page.url
        print(f"[Playwright] URL final após navegação: {url_final}")

        if "login" in url_final.lower() or "acesso.gov.br" in url_final.lower():
            print("[Playwright] ⚠ Redirecionado para login — cookies podem estar expirados.")
            print("[Playwright] Dica: force a renovação via POST /api/sessions/<id>/renovar")
        else:
            print("[Playwright] ✓ eCAC aberto com sucesso e autenticado!")

        print("[Playwright] Browser aberto. Feche a janela para encerrar o script.")

        # Mantém o browser aberto até o usuário fechar
        try:
            page.wait_for_event("close", timeout=0)
        except Exception:
            pass

        browser.close()
        print("[Playwright] Browser fechado. Encerrando.")


# =============================================================================
# Entry point
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Abre o eCAC autenticado usando cookies da API de sessions"
    )
    parser.add_argument(
        "--id",
        type=int,
        default=None,
        help="ID da session a usar (padrão: primeira ativa disponível)",
    )
    parser.add_argument(
        "--url",
        type=str,
        default=ECAC_URL,
        help=f"URL do eCAC para abrir (padrão: {ECAC_URL})",
    )
    args = parser.parse_args()

    print("=" * 55)
    print("  eCAC Viewer — Playwright + API de Sessions")
    print("=" * 55)

    # 1. Busca a session na API
    session = buscar_session(args.id)

    # 2. Abre o browser com os cookies
    abrir_ecac(session["cookies"], args.url)


if __name__ == "__main__":
    main()