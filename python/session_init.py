"""
session_init.py
===============
Inicializa os arquivos de session em sessions/<id>.json para cada
certificado mapeado em python/certificados.json.

Uso:
    python session_init.py
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR     = Path(__file__).parent
SESSIONS_DIR = BASE_DIR.parent / "sessions"
CERT_JSON    = BASE_DIR / "certificados.json"

SESSIONS_DIR.mkdir(exist_ok=True)


def agora_iso():
    return datetime.now(tz=timezone.utc).isoformat()


def carregar_certificados() -> list[dict]:
    if not CERT_JSON.exists():
        print(f"ERRO: {CERT_JSON} não encontrado.")
        sys.exit(1)
    with open(CERT_JSON, encoding="utf-8") as f:
        return json.load(f)


def main():
    certificados = carregar_certificados()
    criados      = 0
    existentes   = 0

    for cert in sorted(certificados, key=lambda c: c["id"]):
        cert_id = cert["id"]
        nome    = cert["nome"]
        path    = SESSIONS_DIR / f"{cert_id}.json"

        if path.exists():
            print(f"[Init] Session {cert_id} ({nome}) já existe — pulando")
            existentes += 1
            continue

        data = {
            "id":               cert_id,
            "nome":             nome,
            "posicao_windows":  cert["posicao_windows"],
            "status":           "inactive",
            "logged_in_at":     None,
            "last_verified_at": None,
            "last_used_at":     None,
            "error_message":    "Session inicializada — login ainda não realizado",
            "cookies":          None,
            "total_cookies":    0,
            "created_at":       agora_iso(),
        }

        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Init] Session {cert_id} ({nome}) criada → {path}")
        criados += 1

    print(f"\nIniciadas: {criados} | Já existiam: {existentes}")


if __name__ == "__main__":
    main()