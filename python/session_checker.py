"""
session_checker.py
==================
Verifica todas as sessions salvas em sessions/*.json usando Playwright.
Para cada session com cookies, tenta acessar o portal eCAC autenticado.
- Acesso OK  → marca status = "active"
- Acesso KO  → marca status = "inactive"
- Sem cookies → marca status = "inactive"

Uso:
    python session_checker.py
"""

import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

# ── Configuração ──────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
LOGS_DIR     = Path(__file__).parent / "logs"

LOGS_DIR.mkdir(exist_ok=True)
SESSIONS_DIR.mkdir(exist_ok=True)

TEST_URL = "https://cav.receita.fazenda.gov.br/"
LOGIN_URL_MARKER = "/autenticacao/login"
SSO_MARKER       = "acesso.gov.br"

TEXTOS_BLOQUEIO = [
    "acesso foi bloqueado por possuir atributos",
    "caracteriza como um acesso automatizado",
    "bloqueado por possuir atributos",
]

# ── Logger ────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / "session_checker.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("session_checker")


# ── Helpers ───────────────────────────────────────────────────────────────────

def listar_sessions() -> list[Path]:
    """Retorna todos os arquivos .json em sessions/, ordenados por nome."""
    return sorted(SESSIONS_DIR.glob("*.json"))


def ler_session(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.error(f"[{path.name}] Erro ao ler JSON: {e}")
        return None


def salvar_session(path: Path, data: dict):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"[{path.name}] Salvo | status: {data['status']}")


def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def cookies_para_playwright(cookies: list) -> list:
    """Converte cookies do formato biscoitos_premium para o formato Playwright."""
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
        # Playwright exige expires como float (epoch)
        # Deixamos sem expires se não tiver — o Playwright aceita
        resultado.append(entry)
    return resultado


# ── Verificação via Playwright ────────────────────────────────────────────────

def verificar_session(session_data: dict, playwright) -> tuple[bool, str]:
    """
    Abre um contexto Playwright com os cookies da session e tenta acessar o eCAC.
    Retorna (True, "OK") se autenticado, (False, motivo) caso contrário.
    """
    cookies = session_data.get("cookies")
    if not cookies:
        return False, "Sem cookies salvos"

    pw_cookies = cookies_para_playwright(cookies)
    if not pw_cookies:
        return False, "Nenhum cookie válido para montar"

    browser = playwright.chromium.launch(headless=True)
    try:
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            )
        )
        context.add_cookies(pw_cookies)
        page = context.new_page()

        try:
            response = page.goto(TEST_URL, wait_until="domcontentloaded", timeout=20_000)
        except Exception as e:
            return False, f"Erro ao navegar: {e}"

        final_url = page.url.lower()

        if LOGIN_URL_MARKER in final_url or SSO_MARKER in final_url:
            return False, f"Redirecionado para login: {page.url}"

        body = ""
        try:
            body = page.content().lower()
        except Exception:
            pass

        for texto in TEXTOS_BLOQUEIO:
            if texto in body:
                return False, f"Bloqueio por automação detectado"

        status_code = response.status if response else 0
        if status_code >= 400:
            return False, f"HTTP {status_code}"

        return True, "OK"

    finally:
        browser.close()


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    arquivos = listar_sessions()
    if not arquivos:
        logger.info("Nenhuma session encontrada em sessions/")
        return

    logger.info(f"Verificando {len(arquivos)} session(s)...")

    ativas   = 0
    inativas = 0

    with sync_playwright() as pw:
        for arquivo in arquivos:
            data = ler_session(arquivo)
            if data is None:
                continue

            cert_id = data.get("id", arquivo.stem)
            logger.info(f"[Session {cert_id}] Verificando...")

            valida, motivo = verificar_session(data, pw)

            data["last_verified_at"] = agora_iso()

            if valida:
                data["status"] = "active"
                data["error_message"] = None
                ativas += 1
                logger.info(f"[Session {cert_id}] ATIVA ✓")
            else:
                data["status"] = "inactive"
                data["error_message"] = motivo
                inativas += 1
                logger.warning(f"[Session {cert_id}] INATIVA — {motivo}")

            salvar_session(arquivo, data)

    logger.info(f"Verificação concluída | ativas: {ativas} | inativas: {inativas}")


if __name__ == "__main__":
    main()