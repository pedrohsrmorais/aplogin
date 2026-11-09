"""
test_api.py
===========
Testa a API inteira contra a réplica local da página (mock_receita.py).

    pip install -r requirements.txt pytest httpx
    python -m pytest tests -q
(fora do Docker, se o Chromium do Playwright não estiver instalado: CHROMIUM_PATH=/caminho/do/chrome)
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

AQUI  = Path(__file__).parent
PORTA = 8765
BASE  = f"http://127.0.0.1:{PORTA}"

os.environ.update({
    "API_SECRET":            "teste",
    "DATA_DIR":              tempfile.mkdtemp(prefix="receita-api-"),
    "URL_AUTORIZACOES":      f"{BASE}/servico/autorizacoes/minhas-autorizacoes",
    "KEEPALIVE_INTERVALO_S": "0",
    "CONSULTA_CACHE_S":      "120",
    "NAV_TIMEOUT_S":         "15",
})
sys.path.insert(0, str(AQUI.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

H = {"x-api-secret": "teste"}
COOKIE_OK  = [{"name": "sessao", "value": "valida", "domain": "127.0.0.1", "path": "/",
               "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax"}]
COOKIE_RUIM = [{"nome": "sessao", "valor": "expirada", "dominio": "127.0.0.1", "path": "/"}]   # formato antigo
STORAGE    = {"origin": BASE, "local_storage": {"auth": "token-123"}}


@pytest.fixture(scope="module")
def client():
    mock = subprocess.Popen([sys.executable, str(AQUI / "mock_receita.py"), str(PORTA)])
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", PORTA), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    try:
        with TestClient(app) as c:
            yield c
    finally:
        mock.terminate()


def test_health_e_auth(client):
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions", headers={"x-api-secret": "errado"}).status_code == 401
    r = client.get("/api/certificados", headers=H).json()
    assert r["total"] == 9


def test_sem_login(client):
    r = client.get("/api/sessions", headers=H).json()
    assert r["ativas"] == 0 and all(s["status"] == "sem_login" for s in r["sessions"])


def test_login_valido_fica_ativo(client):
    r = client.post("/api/sessions/8/cookies", headers=H,
                    json={"cookies": COOKIE_OK, **STORAGE, "titular_cnpj": "44.158.057/0001-99"}).json()
    assert r["status"] == "active", r
    assert r["total_recebidas"] == 5          # 2 páginas da tabela "Recebidas", sem as "Concedidas"
    assert r["titular_cnpj"] == "44.158.057/0001-99"


def test_recebidas(client):
    r = client.get("/api/sessions/audit/recebidas?atualizar=false", headers=H).json()
    docs = {x["documento"]: x for x in r["recebidas"]}
    assert "99.999.999/0001-99" not in docs   # aba Concedidas não entra
    multicolor = docs["89.142.103/0001-08"]
    assert multicolor["nome"] == "MULTICOLOR - INDUSTRIA E COMERCIO DE PIGMENTOS LTDA."   # nome inteiro (title)
    assert (multicolor["validade"], multicolor["validade_iso"], multicolor["situacao"]) == \
        ("30/11/2026", "2026-11-30", "Ativa")
    assert docs["016.333.130-85"]["tipo"] == "CPF"
    assert docs["52.869.726/0001-69"]["situacao"] == "Cancelada"


def test_cookie_expirado_fica_inativo(client):
    r = client.post("/api/sessions/1/cookies", headers=H, json={"cookies": COOKIE_RUIM, **STORAGE}).json()
    assert r["status"] == "inactive" and "login" in r["motivo"]


def test_sem_storage_fica_inativo(client):
    # Cookie bom, mas sem o token do localStorage: o SPA manda para o login
    r = client.post("/api/sessions/3/cookies", headers=H, json={"cookies": COOKIE_OK}).json()
    assert r["status"] == "inactive"


def test_titular_errado_recusado(client):
    r = client.post("/api/sessions/2/cookies", headers=H,
                    json={"cookies": COOKIE_OK, **STORAGE, "titular_cnpj": "44158057000199"})
    assert r.status_code == 409


def test_consulta_cnpj(client):
    r = client.get("/api/cnpj/89142103000108", headers=H).json()
    assert r["encontrado"] is True and r["completo"] is False
    achado = r["resultados"][0]
    assert achado["certificado"]["id"] == 8
    assert achado["empresa"].startswith("MULTICOLOR") and achado["situacao"] == "Ativa"
    assert "Audit Tecnologia" in r["mensagem"] and "30/11/2026" in r["mensagem"]
    assert [s["id"] for s in r["sessoes"]["ativas"]] == [8]


def test_consulta_nao_encontrado(client):
    r = client.get("/api/cnpj/99.999.999/0001-99", headers=H)
    assert r.status_code == 404 or r.json()["encontrado"] is False   # "/" na URL vira outra rota
    r = client.get("/api/cnpj/99999999000199", headers=H).json()
    assert r["encontrado"] is False
    assert client.get("/api/cnpj/123", headers=H).status_code == 400


def test_credenciais_para_usar_sessao(client):
    r = client.get("/api/sessions/8/credenciais", headers=H).json()
    assert r["ativa"] is True and r["origin"] == BASE
    assert r["local_storage"] == {"auth": "token-123"}
    assert any(c["name"] == "sessao" for c in r["cookies"])
    assert r["url"].endswith("/servico/autorizacoes/minhas-autorizacoes")
    assert client.get("/api/sessions/9/credenciais", headers=H).status_code == 409   # sem login
    assert client.get("/api/sessions/8/credenciais").status_code == 401


def test_html_da_leitura(client):
    r = client.get("/api/sessions/8/html", headers=H)
    assert r.status_code == 200 and "Recebidas" in r.text
