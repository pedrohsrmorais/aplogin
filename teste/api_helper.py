"""
api_helper.py
=============
Funções utilitárias compartilhadas pelos scripts de teste.
"""

import json
import time
import urllib.request
import urllib.error

BASE_URL   = "http://localhost:3067/api"
API_SECRET = "naruto_ep_48_e_49"         # mesmo valor configurado no auth.middleware.js
POLL_MAX   = 30                          # tentativas máximas de polling (30 × 10s = 5 min)
POLL_WAIT  = 10                          # segundos entre cada polling


def _headers():
    return {
        "Content-Type": "application/json",
        "x-api-secret": API_SECRET,      # header esperado pelo auth.middleware.js
    }


def _request(method: str, path: str) -> dict:
    url = f"{BASE_URL}{path}"
    req = urllib.request.Request(url, method=method, headers=_headers())
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return {"status": r.status, "body": json.loads(r.read())}
    except urllib.error.HTTPError as e:
        body = {}
        try:
            body = json.loads(e.read())
        except Exception:
            pass
        return {"status": e.code, "body": body}
    except Exception as e:
        return {"status": 0, "body": {"error": str(e)}}


def disparar_renovacao(session_id: int) -> bool:
    """
    Força a renovação de uma session via POST /sessions/:id/renovar.
    Retorna True se o disparo foi aceito (202).
    """
    print(f"  → POST /api/sessions/{session_id}/renovar")
    res = _request("POST", f"/sessions/{session_id}/renovar")
    print(f"  ← HTTP {res['status']} | {res['body'].get('message', res['body'])}")
    return res["status"] == 202


def aguardar_sessao_ativa(session_id: int) -> dict | None:
    """
    Faz polling em GET /sessions/:id até a session ficar ativa ou esgotar as tentativas.
    Retorna o payload com cookies em caso de sucesso, ou None em falha.
    """
    print(f"\n  Aguardando session {session_id} ficar ativa (até {POLL_MAX * POLL_WAIT}s)...")

    for tentativa in range(1, POLL_MAX + 1):
        res = _request("GET", f"/sessions/{session_id}")
        status_http = res["status"]
        body        = res["body"]
        status_sess = body.get("status", "?")

        print(f"  [{tentativa:02d}/{POLL_MAX}] HTTP {status_http} | status={status_sess}")

        if status_http == 200 and status_sess == "active":
            total = body.get("total_cookies", 0)
            print(f"  ✓ Session ativa! {total} cookies salvos.")
            return body

        if status_http not in (200, 202):
            print(f"  ✗ Resposta inesperada: {body}")
            return None

        if tentativa < POLL_MAX:
            time.sleep(POLL_WAIT)

    print(f"  ✗ Timeout: session {session_id} não ficou ativa após {POLL_MAX} tentativas.")
    return None


def exibir_resumo(nome: str, session_id: int, resultado: dict | None):
    print("\n" + "=" * 55)
    if resultado:
        print(f"  RESULTADO: SUCESSO — {nome} (session {session_id})")
        print(f"  logged_in_at : {resultado.get('logged_in_at')}")
        print(f"  total_cookies: {resultado.get('total_cookies')}")
    else:
        print(f"  RESULTADO: FALHA — {nome} (session {session_id})")
        print("  Verifique os logs em python/logs/session_renewer.log")
    print("=" * 55)