"""
session_watchdog.py
===================
Serviço que monitora todas as sessions e renova automaticamente
as que estão inativas ou com login há mais de MAX_AGE_HOURS horas.

Roda em loop contínuo — ideal para instalar como serviço do Windows
via NSSM ou Task Scheduler com "repeat every 1 minute".

Uso:
    python session_watchdog.py
    python session_watchdog.py --interval 300   # verifica a cada 5 min (padrão)
    python session_watchdog.py --max-age 3      # renova se login > 3h (padrão)
    python session_watchdog.py --dry-run        # só mostra o que faria, sem logar
"""

import argparse
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from queue import Queue, Empty
from threading import Thread, Event

# ── Paths ──────────────────────────────────────────────────────────────────────

BASE_DIR     = Path(__file__).parent.parent
SESSIONS_DIR = BASE_DIR / "sessions"
PYTHON_DIR   = Path(__file__).parent
LOGS_DIR     = PYTHON_DIR / "logs"

LOGS_DIR.mkdir(exist_ok=True)

# ── Argparse ──────────────────────────────────────────────────────────────────

parser = argparse.ArgumentParser(description="Watchdog de sessions eCAC")
parser.add_argument("--interval",  type=int,   default=300,   help="Intervalo entre varreduras em segundos (padrão: 300 = 5 min)")
parser.add_argument("--max-age",   type=float, default=3.0,   help="Idade máxima do login em horas antes de renovar (padrão: 3)")
parser.add_argument("--dry-run",   action="store_true",        help="Apenas lista o que faria, sem executar logins")
parser.add_argument("--once",      action="store_true",        help="Executa uma varredura e sai (útil para Task Scheduler)")
args = parser.parse_args()

MAX_AGE_HOURS = args.max_age
CHECK_INTERVAL = args.interval

# ── Logger ────────────────────────────────────────────────────────────────────

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOGS_DIR / "session_watchdog.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("session_watchdog")

# Versão inicial: login 100% manual (painel_sessions.py). O watchdog só roda
# com AUTO_LOGIN=1 — sem isso a tarefa agendada sai sem abrir o Chrome.
if os.getenv("AUTO_LOGIN") != "1":
    logger.info("[WATCHDOG] AUTO_LOGIN desligado — login manual pelo painel. Nada a fazer.")
    sys.exit(0)

# Importa o módulo de login (mesmo diretório)
sys.path.insert(0, str(PYTHON_DIR))
import standalone_login as login_mod
login_mod.logger = logger


# ── Helpers ───────────────────────────────────────────────────────────────────

def agora() -> datetime:
    return datetime.now(tz=timezone.utc)


def agora_iso() -> str:
    return agora().isoformat()


def listar_sessions() -> list[tuple[Path, dict]]:
    resultado = []
    for arquivo in sorted(SESSIONS_DIR.glob("*.json")):
        try:
            data = json.loads(arquivo.read_text(encoding="utf-8"))
            resultado.append((arquivo, data))
        except Exception as e:
            logger.error(f"[WATCHDOG] Erro ao ler {arquivo.name}: {e}")
    resultado.sort(key=lambda x: x[1].get("id", 0))
    return resultado


def precisa_renovar(data: dict) -> tuple[bool, str]:
    """
    Retorna (True, motivo) se a session precisa ser renovada.
    """
    status = data.get("status", "inactive")

    # Inativa explicitamente
    if status != "active":
        return True, f"status={status}"

    # Sem cookies
    if not data.get("cookies"):
        return True, "sem cookies"

    # Login muito antigo
    logged_in_at = data.get("logged_in_at")
    if not logged_in_at:
        return True, "logged_in_at ausente"

    try:
        dt = datetime.fromisoformat(logged_in_at)
        # Garante timezone UTC
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        idade = agora() - dt
        limite = timedelta(hours=MAX_AGE_HOURS)
        if idade > limite:
            horas = idade.total_seconds() / 3600
            return True, f"login há {horas:.1f}h (limite={MAX_AGE_HOURS}h)"
    except Exception as e:
        return True, f"erro ao parsear logged_in_at: {e}"

    return False, "ok"


def extrair_cookies_via_playwright() -> list[dict]:
    """Extrai cookies do Chrome aberto via CDP."""
    from datetime import datetime, timezone
    from playwright.sync_api import sync_playwright

    cookies_raw = []
    with sync_playwright() as pw:
        browser = pw.chromium.connect_over_cdp(f"http://localhost:{login_mod.CDP_PORT}")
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
                    "expira": (
                        datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
                        if expires and expires > 0 else None
                    ),
                })
        browser.close()
    return cookies_raw


def renovar_session(path: Path, data: dict) -> bool:
    """
    Executa o login para uma session e salva os cookies.
    Roda de forma SÍNCRONA — o watchdog garante que só uma roda por vez.
    """
    cert_id = data.get("id")
    posicao = data.get("posicao_windows", cert_id)

    logger.info(f"[WATCHDOG] [{cert_id}] Iniciando renovação (posicao_windows={posicao})...")

    try:
        sucesso = login_mod.executar_login(
            cnpj="",
            certificado_id=posicao,
            max_tentativas=login_mod.TENTATIVAS,
        )
    except login_mod.SemProcuracaoError as e:
        logger.error(f"[WATCHDOG] [{cert_id}] Sem procuração: {e}")
        _marcar_erro(path, data, f"Sem procuração: {e}")
        return False
    except Exception as e:
        logger.error(f"[WATCHDOG] [{cert_id}] Falha no login: {e}")
        _marcar_erro(path, data, f"Falha no login: {e}")
        return False

    if not sucesso:
        _marcar_erro(path, data, "Login retornou False")
        return False

    logger.info(f"[WATCHDOG] [{cert_id}] Login OK — extraindo cookies...")

    try:
        cookies = extrair_cookies_via_playwright()
    except Exception as e:
        logger.error(f"[WATCHDOG] [{cert_id}] Falha ao extrair cookies: {e}")
        _marcar_erro(path, data, f"Falha ao extrair cookies: {e}")
        return False

    if not cookies:
        _marcar_erro(path, data, "Nenhum cookie retornado")
        return False

    agora_str = agora_iso()
    data.update({
        "status":           "active",
        "logged_in_at":     agora_str,
        "last_verified_at": agora_str,
        "error_message":    None,
        "cookies":          cookies,
        "total_cookies":    len(cookies),
    })
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"[WATCHDOG] [{cert_id}] ✓ Renovada | {len(cookies)} cookies")
    return True


def _marcar_erro(path: Path, data: dict, msg: str):
    data["status"]           = "inactive"
    data["error_message"]    = msg
    data["last_verified_at"] = agora_iso()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.error(f"[WATCHDOG] [{data.get('id')}] Marcado inativo: {msg}")


# ── Varredura ─────────────────────────────────────────────────────────────────

def varrer_e_renovar():
    """
    Lê todas as sessions, monta uma fila das que precisam renovar,
    e processa UMA DE CADA VEZ (sem paralelo — um Chrome por vez).
    """
    sessions = listar_sessions()
    if not sessions:
        logger.info("[WATCHDOG] Nenhuma session encontrada.")
        return

    fila = []
    for path, data in sessions:
        precisa, motivo = precisa_renovar(data)
        cert_id = data.get("id")
        if precisa:
            logger.info(f"[WATCHDOG] [{cert_id}] Precisa renovar — {motivo}")
            fila.append((path, data))
        else:
            logger.info(f"[WATCHDOG] [{cert_id}] OK — {motivo}")

    if not fila:
        logger.info("[WATCHDOG] Todas as sessions estão ativas e dentro do prazo.")
        return

    logger.info(f"[WATCHDOG] {len(fila)} session(s) para renovar: {[d.get('id') for _, d in fila]}")

    if args.dry_run:
        logger.info("[WATCHDOG] --dry-run ativo: nenhum login será executado.")
        return

    # ── Fila sequencial — UMA sessão por vez ─────────────────────────────────
    sucessos = 0
    falhas   = 0
    for path, data in fila:
        ok = renovar_session(path, data)
        if ok:
            sucessos += 1
        else:
            falhas += 1
        # Pequena pausa entre logins para o Chrome fechar limpo
        if len(fila) > 1:
            logger.info("[WATCHDOG] Aguardando 5s antes da próxima session...")
            time.sleep(5)

    logger.info(f"[WATCHDOG] Varredura concluída | sucesso={sucessos} | falha={falhas}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    logger.info("=" * 60)
    logger.info(f"session_watchdog.py | max_age={MAX_AGE_HOURS}h | interval={CHECK_INTERVAL}s")
    logger.info("=" * 60)

    if args.once:
        # Modo Task Scheduler: roda uma vez e sai
        varrer_e_renovar()
        return

    # Modo serviço: loop contínuo
    logger.info(f"[WATCHDOG] Iniciando loop contínuo (Ctrl+C para parar)...")
    while True:
        try:
            varrer_e_renovar()
        except Exception as e:
            logger.error(f"[WATCHDOG] Erro inesperado na varredura: {e}", exc_info=True)

        logger.info(f"[WATCHDOG] Próxima varredura em {CHECK_INTERVAL}s...")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()