"""
renovar_session.py
==================
Força a renovação de uma sessão via API do eCAC Session Manager.

Uso:
    python renovar_session.py
"""

import requests

# =============================================================================
# CONFIGURAÇÃO — edite aqui
# =============================================================================

API_BASE_URL = "http://192.168.4.175:3067"
API_SECRET   = "naruto_ep_48_e_49"
SESSION_ID   = 1

# =============================================================================

def renovar_session(api_base: str, session_id: int, api_secret: str):
    url = f"{api_base}/api/sessions/{session_id}/renovar"
    print(f"[API] POST {url}")

    resp = requests.post(
        url,
        headers={"x-api-secret": api_secret},
        timeout=10,
    )

    print(f"[API] Status: {resp.status_code}")
    print(f"[API] Resposta: {resp.json()}")
    return resp


if __name__ == "__main__":
    renovar_session(
        api_base=API_BASE_URL,
        session_id=SESSION_ID,
        api_secret=API_SECRET,
    )