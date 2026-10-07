"""
logs_session.py
===============
Lê o log de uma renovação pelo job_id (mesmo após terminar).

Uso:
    python logs_session.py 3ae8cd93          # lê o log do job
    python logs_session.py 3ae8cd93 200      # últimas 200 linhas
"""

import sys
import requests

API_URL    = "http://192.168.4.175:3067"
API_SECRET = "naruto_ep_48_e_49"
HEADERS    = {"x-api-secret": API_SECRET}

if len(sys.argv) < 2:
    print("Uso: python logs_session.py <job_id> [linhas]")
    print("Exemplo: python logs_session.py 3ae8cd93")
    sys.exit(1)

JOB_ID   = sys.argv[1]
N_LINHAS = int(sys.argv[2]) if len(sys.argv) > 2 else 100

print(f"[GET] /api/logs/job/{JOB_ID} ({N_LINHAS} linhas)...")

r = requests.get(
    f"{API_URL}/api/logs/job/{JOB_ID}",
    params={"lines": N_LINHAS},
    headers=HEADERS,
)

if r.status_code == 404:
    print(f"[Erro] Log do job '{JOB_ID}' não encontrado.")
    print("[Dica] Confirme o job_id na resposta do renovar_session.py")
    sys.exit(1)

if r.status_code != 200:
    print(f"[Erro] {r.status_code} → {r.text}")
    sys.exit(1)

linhas = r.json().get("lines", [])
print(f"{'─' * 60}")
print(f"[Log do job {JOB_ID}] ({len(linhas)} linhas)")
print(f"{'─' * 60}")
for linha in linhas:
    print(linha)
print(f"{'─' * 60}")