"""
ver_logs.py
===========
Busca e exibe os logs da API do eCAC Session Manager.

Uso:
    python ver_logs.py
    python ver_logs.py --lines 100
"""

import argparse
import requests

# =============================================================================
# CONFIGURAÇÃO — edite aqui
# =============================================================================

API_BASE_URL = "http://192.168.4.175:3067"
API_SECRET   = "naruto_ep_48_e_49"
LINES        = 50

# =============================================================================

def ver_logs(api_base: str, api_secret: str, lines: int):
    url = f"{api_base}/api/logs?lines={lines}"
    print(f"[API] GET {url}\n")

    resp = requests.get(
        url,
        headers={"x-api-secret": api_secret},
        timeout=10,
    )

    if not resp.ok:
        print(f"[ERRO] Status {resp.status_code}: {resp.text}")
        return

    data = resp.json()

    print("=" * 60)
    print(f"  STDOUT (últimas {lines} linhas)")
    print("=" * 60)
    for linha in data.get("out", []):
        print(linha)

    print()
    print("=" * 60)
    print(f"  STDERR (últimas {lines} linhas)")
    print("=" * 60)
    for linha in data.get("error", []):
        print(linha)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Ver logs da API eCAC")
    parser.add_argument(
        "--lines",
        type=int,
        default=LINES,
        help=f"Número de linhas a exibir (padrão: {LINES})",
    )
    args = parser.parse_args()

    ver_logs(
        api_base=API_BASE_URL,
        api_secret=API_SECRET,
        lines=args.lines,
    )