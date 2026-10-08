"""
session_renewer.py
==================
Lê todas as sessions inativas em sessions/*.json e executa o login
para cada uma usando ecac_login_chrome.py (standalone).

Fluxo:
  1. Lista sessions com status != "active"
  2. Para cada uma, chama ecac_login_chrome.executar_login(certificado_id=N)
  3. Extrai os cookies do Chrome via CDP (Playwright)
  4. Salva os cookies e marca a session como "active"
  5. Fecha o Chrome antes de processar o próximo

Uso:
    python session_renewer.py
    python session_renewer.py --force   # renova TODAS, inclusive as ativas
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from playwright.sync_api import sync_playwright

# Versão inicial: login 100% manual (painel_sessions.py). O login automático
# só roda com AUTO_LOGIN=1 — sem isso sai sem abrir o Chrome nem tocar nas sessions.
if __name__ == "__main__" and os.getenv("AUTO_LOGIN") != "1":
    print("session_renewer: AUTO_LOGIN desligado — faça o login manual pelo painel_sessions.py.")
    sys.exit(0)

# Adiciona o diretório python/ ao path para importar ecac_login_chrome
sys.path.insert(0, str(Path(__file__).parent))

import standalone_login as login_mod

# ── Configuração ──────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
LOGS_DIR     = Path(__file__).parent / "logs"

LOGS_DIR.mkdir(exist_ok=True)
SESSIONS_DIR.mkdir(exist_ok=True)

CDP_URL = "http://localhost:9222"

# ── Argparse (antecipado para configurar o log com o job_id) ─────────────────

parser = argparse.ArgumentParser(description="Renova sessions eCAC inativas")
parser.add_argument(
    "--force",
    action="store_true",
    help="Renova TODAS as sessions, incluindo as já ativas",
)
parser.add_argument(
    "--session-id",
    type=int,
    default=None,
    help="Renova apenas a session com este ID",
)
parser.add_argument(
    "--job-id",
    type=str,
    default=None,
    help="ID do job para nomear o arquivo de log (ex: a1b2c3d4)",
)
args = parser.parse_args()

# ── Logger ────────────────────────────────────────────────────────────────────

log_filename = f"session_renewer_{args.job_id}.log" if args.job_id else "session_renewer.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / log_filename, encoding="utf-8"),
    ],
)
logger = logging.getLogger("session_renewer")

# Redireciona o logger do módulo de login para o mesmo handler
login_mod.logger = logger


# ── Helpers ───────────────────────────────────────────────────────────────────

def agora_iso() -> str:
    return datetime.now(tz=timezone.utc).isoformat()

def listar_sessions_inativas(force: bool = False, session_id: int = None) -> list[tuple[Path, dict]]:
    resultado = []
    for arquivo in sorted(SESSIONS_DIR.glob("*.json")):
        try:
            data = json.loads(arquivo.read_text(encoding="utf-8"))
        except Exception as e:
            logger.error(f"Erro ao ler {arquivo.name}: {e}")
            continue

        # Filtra pelo id específico se passado
        if session_id is not None and data.get("id") != session_id:
            continue

        status = data.get("status", "inactive")
        if force or status != "active":
            resultado.append((arquivo, data))

    resultado.sort(key=lambda x: x[1].get("id", 0))
    return resultado

def extrair_cookies_via_playwright(porta: int = 9222) -> list[dict]:
    """
    Conecta ao Chrome já logado via CDP e extrai todos os cookies.
    Retorna lista no formato compatível com o session JSON.
    """
    cdp_url = f"http://localhost:{porta}"
    cookies_raw = []

    with sync_playwright() as pw:
        logger.info(f"[Cookies] Conectando ao Chrome via CDP ({cdp_url})...")
        browser = pw.chromium.connect_over_cdp(cdp_url)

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

        # Desconecta sem matar o Chrome
        browser.close()

    logger.info(f"[Cookies] {len(cookies_raw)} cookies extraídos")
    return cookies_raw


def salvar_session(path: Path, data: dict):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def marcar_erro(path: Path, data: dict, mensagem: str):
    data["status"]        = "inactive"
    data["error_message"] = mensagem
    data["last_verified_at"] = agora_iso()
    salvar_session(path, data)
    logger.error(f"[{path.name}] Marcado como inativo: {mensagem}")


# ── Renovação de uma session ──────────────────────────────────────────────────

def renovar_session(path: Path, data: dict) -> bool:
    """
    Executa login para uma session e salva os cookies.
    Retorna True em caso de sucesso.
    """
    cert_id = data.get("id")
    logger.info(f"{'=' * 50}")
    logger.info(f"[Session {cert_id}] Iniciando renovação...")

    # ── Login via ecac_login_chrome ───────────────────────────────────────
    try:
        posicao = data.get("posicao_windows", cert_id)  # lê do JSON da session
        sucesso = login_mod.executar_login(
            cnpj="",
            certificado_id=posicao,   # ← agora passa a posição real na janela do Windows
            max_tentativas=login_mod.TENTATIVAS,
        )
    except login_mod.SemProcuracaoError as e:
        marcar_erro(path, data, f"Sem procuração: {e}")
        return False
    except Exception as e:
        marcar_erro(path, data, f"Falha no login: {e}")
        return False

    if not sucesso:
        marcar_erro(path, data, "Login retornou False sem exceção")
        return False

    logger.info(f"[Session {cert_id}] Login concluído, extraindo cookies...")

    # ── Extração de cookies ───────────────────────────────────────────────
    try:
        cookies = extrair_cookies_via_playwright(porta=login_mod.CDP_PORT)
    except Exception as e:
        marcar_erro(path, data, f"Falha ao extrair cookies: {e}")
        return False

    if not cookies:
        marcar_erro(path, data, "Nenhum cookie retornado após login")
        return False

    # ── Salva session ─────────────────────────────────────────────────────
    agora = agora_iso()
    data.update({
        "status":           "active",
        "logged_in_at":     agora,
        "last_verified_at": agora,
        "error_message":    None,
        "cookies":          cookies,
        "total_cookies":    len(cookies),
    })
    salvar_session(path, data)
    logger.info(f"[Session {cert_id}] ✓ Renovada com sucesso | {len(cookies)} cookies")
    return True


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    sessions = listar_sessions_inativas(force=args.force, session_id=args.session_id)
    if not sessions:
        logger.info("Nenhuma session inativa encontrada.")
        return

    if args.job_id:
        logger.info(f"Job ID: {args.job_id}")

    modo = "TODAS (--force)" if args.force else "inativas"
    logger.info(f"Sessions {modo} para renovar: {len(sessions)}")

    sucessos = 0
    falhas   = 0

    for path, data in sessions:
        ok = renovar_session(path, data)
        if ok:
            sucessos += 1
        else:
            falhas += 1
        if len(sessions) > 1:
            logger.info("Aguardando 5s antes do próximo login...")
            time.sleep(5)

    logger.info(f"{'=' * 50}")
    logger.info(f"Renovação concluída | sucesso: {sucessos} | falhas: {falhas}")

if __name__ == "__main__":
    main()