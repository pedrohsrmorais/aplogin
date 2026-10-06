import json
import random
from pathlib import Path
from datetime import datetime

from playwright.sync_api import sync_playwright


ARQUIVO = Path(__file__).resolve().parent / "biscoitos.json"

if not ARQUIVO.exists():
    raise FileNotFoundError(f"Arquivo '{ARQUIVO}' não encontrado.")

dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))

URL_DESTINO = "https://cav.receita.fazenda.gov.br/ecac/#"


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
            dt = datetime.fromisoformat(c["expira"])
            cookie["expires"] = dt.timestamp()
        cookies.append(cookie)
    return cookies


def log_request(request):
    if request.is_navigation_request():
        print(f"[REQUEST]  {request.method} {request.url}")


def log_response(response):
    if response.request.is_navigation_request():
        print(f"[RESPONSE] {response.status} {response.url}")


def log_frame(frame):
    if frame == page.main_frame:
        print(f"[FRAME]    URL atual: {frame.url}")


def mostrar_cookies(context):
    cookies = context.cookies()
    print("\n" + "=" * 70)
    print("COOKIES CARREGADOS PELO PLAYWRIGHT")
    print("=" * 70)
    if not cookies:
        print("Nenhum cookie foi carregado.")
    else:
        for c in cookies:
            print(
                f"name={c['name']} | "
                f"domain={c['domain']} | "
                f"httpOnly={c['httpOnly']} | "
                f"secure={c['secure']} | "
                f"sameSite={c['sameSite']}"
            )
    print("=" * 70)
    print(f"Total de cookies: {len(cookies)}")


USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/129.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36",
]

RESOLUCOES = [
    {"width": 1920, "height": 1080},
    {"width": 1366, "height": 768},
    {"width": 1440, "height": 900},
    {"width": 1280, "height": 800},
]

user_agent = random.choice(USER_AGENTS)
viewport   = random.choice(RESOLUCOES)

cookies_playwright = converter_cookies(dados["cookies"])

with sync_playwright() as p:
    browser = p.chromium.launch(
        headless=False,
        args=["--disable-blink-features=AutomationControlled"],
    )

    context = browser.new_context(
        viewport=viewport,
        user_agent=user_agent,
        locale="pt-BR",
        timezone_id="America/Sao_Paulo",
        color_scheme="light",
        device_scale_factor=1,
        is_mobile=False,
        has_touch=False,
        extra_http_headers={
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate, br",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Connection": "keep-alive",
        },
    )

    context.add_init_script("""
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        Object.defineProperty(navigator, 'plugins',   { get: () => [1, 2, 3, 4, 5] });
        Object.defineProperty(navigator, 'languages', { get: () => ['pt-BR', 'pt', 'en-US', 'en'] });
        window.chrome = { runtime: {} };
    """)

    context.add_cookies(cookies_playwright)

    page = context.new_page()

    page.on("request",       log_request)
    page.on("response",      log_response)
    page.on("framenavigated", log_frame)

    print("=" * 70)
    print("RESTAURAÇÃO DA SESSÃO")
    print("=" * 70)
    print(f"URL destino:  {URL_DESTINO}")
    print(f"User-Agent:   {user_agent}")
    print(f"Viewport:     {viewport['width']}x{viewport['height']}")
    print("=" * 70)

    mostrar_cookies(context)

    print("\n[AÇÃO] Abrindo URL...\n")

    try:
        response = page.goto(
            URL_DESTINO,
            wait_until="domcontentloaded",
            timeout=60_000,
        )

        print("\n" + "=" * 70)
        print("RESULTADO")
        print("=" * 70)

        if response:
            print(f"Status inicial: {response.status}")
            print(f"URL da resposta: {response.url}")

        print(f"URL final: {page.url}")
        print("=" * 70)

        if page.url != URL_DESTINO:
            print("\n[REDIRECT] A URL final é diferente da URL destino.")

        if "login" in page.url.lower():
            print("[ATENÇÃO] Redirecionado para login — sessão expirada.")
        else:
            print("[OK] Sessão restaurada com sucesso.")

    except Exception as exc:
        print("\n[ERRO]")
        print(type(exc).__name__)
        print(str(exc))

    # ── faça o que precisar aqui ──────────────────────────────────────────
    # page.click("...")
    # page.fill("...", "valor")
    # page.screenshot(path="resultado.png")
    # ─────────────────────────────────────────────────────────────────────

    print("\nNavegador permanece aberto.")
    print("Pressione CTRL+C para encerrar.")

    try:
        while True:
            page.wait_for_timeout(1000)
    except KeyboardInterrupt:
        print("\nEncerrando...")
    finally:
        browser.close()