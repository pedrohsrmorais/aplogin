"""
ver_logs_renovacao.py
=====================
Força a renovação de uma session e acompanha os logs do job.
Uso:
    python ver_logs_renovacao.py          # renova session 1
    python ver_logs_renovacao.py 3        # renova session 3
"""

import sys
import time
import requests

API_URL    = "http://192.168.4.175:3067"
API_SECRET = "naruto_ep_48_e_49"
HEADERS    = {"x-api-secret": API_SECRET}

SESSION_ID = int(sys.argv[1]) if len(sys.argv) > 1 else 1

# ── 1. Dispara a renovação ────────────────────────────────────────────────────
print(f"[POST] /api/sessions/{SESSION_ID}/renovar")
resp = requests.post(f"{API_URL}/api/sessions/{SESSION_ID}/renovar", headers=HEADERS)
data = resp.json()
print(f"[Status] {resp.status_code} → {data}")

job_id = data.get("job_id")
print(f"[Job ID] {job_id}" if job_id else "[Aviso] Resposta sem job_id — não será possível acompanhar log específico.")