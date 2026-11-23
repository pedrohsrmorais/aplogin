"""
test_api.py
===========
Testa a API inteira contra a réplica local da página (mock_receita.py): várias sessões por
certificado, verificação, reservas (fila de sessões), renovação, conclusão, vencimento e liberação.

    pip install -r requirements.txt pytest httpx
    python -m pytest tests -q
(fora do Docker, se o Chromium do Playwright não estiver instalado: CHROMIUM_PATH=/caminho/do/chrome)
"""

import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

AQUI  = Path(__file__).parent
PORTA = 8765
BASE  = f"http://127.0.0.1:{PORTA}"
sys.path.insert(0, str(AQUI.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import certificados, config, store  # noqa: E402
from app.main import app  # noqa: E402

H = {"x-api-secret": "teste"}
COOKIE_OK  = [{"name": "sessao", "value": "valida", "domain": "127.0.0.1", "path": "/",
               "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax"}]
COOKIE_RUIM = [{"nome": "sessao", "valor": "expirada", "dominio": "127.0.0.1", "path": "/"}]   # formato antigo
STORAGE    = {"origin": BASE, "local_storage": {"auth": "token-123"}}
LOGIN_OK   = {"cookies": COOKIE_OK, **STORAGE, "titular_cnpj": "44.158.057/0001-99"}


@pytest.fixture(scope="module")
def client():
    store.preparar_diretorios()
    for cert, n in certificados.todas_sessoes():           # começa do zero (outros testes gravam sessões)
        store.apagar(cert["id"], n)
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


def _sessao(client, cert, n):
    return client.get(f"/api/sessions/{cert}/{n}", headers=H).json()


def _esperar(condicao, segundos=30):
    fim = time.time() + segundos
    while time.time() < fim:
        if condicao():
            return True
        time.sleep(0.25)
    return False


# ── Sessões ───────────────────────────────────────────────────────────────────

def test_health_e_auth(client):
    r = client.get("/api/health").json()
    assert r["ok"] is True and r["versao"].startswith("3.") and "reservas" in r["recursos"]
    assert r["sessoes_por_certificado"] == 5
    assert client.get("/api/sessions").status_code == 401
    assert client.get("/api/sessions", headers={"x-api-secret": "errado"}).status_code == 401
    certs = client.get("/api/certificados", headers=H).json()
    assert certs["total"] == 9 and all(c["sessoes"] == 5 for c in certs["certificados"])


def test_sem_login(client):
    r = client.get("/api/sessions", headers=H).json()
    assert r["totais"]["total"] == 45 and r["totais"]["sem_login"] == 45 and r["totais"]["livres"] == 0
    bloco = r["certificados"][7]
    assert bloco["certificado"]["id"] == 8 and [s["sessao"] for s in bloco["sessoes"]] == [1, 2, 3, 4, 5]
    assert all(s["status"] == "sem_login" for s in bloco["sessoes"])


def test_logar_varias_sessoes_do_mesmo_certificado(client):
    for n in (1, 2):
        r = client.post(f"/api/sessions/8/{n}/cookies", headers=H, json=LOGIN_OK).json()
        assert r["status"] == "active" and r["livre"] is True, r
        assert r["sessao"] == n and r["chave"] == f"8-{n}" and r["titular_cnpj"] == "44.158.057/0001-99"
    bloco = client.get("/api/sessions/audit", headers=H).json()        # aceita o profile_key
    assert bloco["contagem"]["livres"] == 2 and bloco["contagem"]["sem_login"] == 3


def test_sessao_inexistente(client):
    assert client.get("/api/sessions/8/6", headers=H).status_code == 404
    assert client.get("/api/sessions/8/0", headers=H).status_code == 404
    assert client.get("/api/sessions/99/1", headers=H).status_code == 404


def test_cookie_expirado_fica_inativo(client):
    inicio = time.monotonic()
    r = client.post("/api/sessions/1/1/cookies", headers=H, json={"cookies": COOKIE_RUIM, **STORAGE}).json()
    assert r["status"] == "inactive" and "login" in r["motivo"]
    assert time.monotonic() - inicio >= config.ESPERA_INATIVA_S   # insistiu antes de dar como inativa


def _cookie(nome, valor):
    return {"name": nome, "value": valor, "domain": "127.0.0.1", "path": "/", "expires": -1,
            "httpOnly": False, "secure": False, "sameSite": "Lax"}


def test_pagina_lenta_nao_derruba_a_sessao(client):
    # A aba Recebidas mostra "Nenhum registro" por 7s antes de montar a tabela
    login = {"cookies": COOKIE_OK + [_cookie("lento", "7")], **STORAGE}
    r = client.post("/api/sessions/4/1/cookies", headers=H, json=login).json()
    assert r.get("status") == "active", r
    client.delete("/api/sessions/4/1", headers=H)


def test_passar_pelo_login_e_voltar_nao_derruba_a_sessao(client):
    # O gov.br manda para o login e volta sozinho para a página já logada
    login = {"cookies": COOKIE_OK + [_cookie("sso", "1")], **STORAGE}
    r = client.post("/api/sessions/5/1/cookies", headers=H, json=login).json()
    assert r.get("status") == "active", r
    client.delete("/api/sessions/5/1", headers=H)


def test_sem_storage_fica_inativo(client):
    # Cookie bom, mas sem o token do localStorage: o SPA manda para o login
    r = client.post("/api/sessions/3/1/cookies", headers=H, json={"cookies": COOKIE_OK}).json()
    assert r["status"] == "inactive"


def test_titular_errado_recusado(client):
    r = client.post("/api/sessions/2/1/cookies", headers=H,
                    json={"cookies": COOKIE_OK, **STORAGE, "titular_cnpj": "44158057000199"})
    assert r.status_code == 409


def test_verificar_sessao_e_certificado(client):
    r = client.post("/api/sessions/8/1/status", headers=H).json()
    assert r["status"] == "active" and r["last_check_at"]
    bloco = client.post("/api/sessions/8/status", headers=H).json()
    assert bloco["contagem"]["livres"] == 2
    assert client.get("/api/sessions/8/1/html", headers=H).text.count("Recebidas") >= 1


def test_credenciais_sem_reservar(client):
    r = client.get("/api/sessions/8/1/credenciais", headers=H).json()
    assert r["ativa"] is True and r["origin"] == BASE and r["local_storage"] == {"auth": "token-123"}
    assert any(c["name"] == "sessao" for c in r["cookies"])
    assert r["url"] == config.URL_PORTAL and r["url_verificacao"].endswith("/minhas-autorizacoes")
    assert client.get("/api/sessions/9/1/credenciais", headers=H).status_code == 409   # sem login
    assert client.get("/api/sessions/8/1/credenciais").status_code == 401
    assert _sessao(client, 8, 1)["status"] == "active"                                  # não ocupou


# ── Reservas ──────────────────────────────────────────────────────────────────

def test_reservar_e_concluir(client):
    r = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "robo-a"})
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["token"] and a["certificado"]["id"] == 8 and a["sessao"] in (1, 2) and a["cliente"] == "robo-a"
    assert a["cookies"] and a["local_storage"] == {"auth": "token-123"} and a["url"] == config.URL_PORTAL
    s = _sessao(client, 8, a["sessao"])
    assert s["status"] == "busy" and s["ocupada"] and s["reserva"]["cliente"] == "robo-a"
    assert "token" not in s["reserva"]                                   # o token não aparece na listagem

    b = client.post("/api/reservas", headers=H, json={"certificado": "44.158.057/0001-99", "cliente": "robo-b"}).json()
    assert b["sessao"] != a["sessao"]                                    # a outra sessão livre

    sem = client.post("/api/reservas", headers=H, json={"certificado": "audit", "cliente": "robo-c"})
    assert sem.status_code == 409 and "Nenhuma sessão livre" in sem.json()["error"]

    # Ocupada: não verifica, não aceita login novo, não apaga
    assert client.post(f"/api/sessions/8/{a['sessao']}/status", headers=H).status_code == 409
    assert client.post(f"/api/sessions/8/{a['sessao']}/cookies", headers=H, json=LOGIN_OK).status_code == 409
    assert client.delete(f"/api/sessions/8/{a['sessao']}", headers=H).status_code == 409

    visao = client.get("/api/reservas", headers=H).json()
    assert visao["totais"]["ocupadas"] == 2 and "token" not in json.dumps(visao)

    fim = client.post(f"/api/reservas/{a['token']}/concluir", headers=H, json={}).json()
    assert fim["status"] == "active" and fim["ultima_reserva"]["cliente"] == "robo-a"
    assert fim["ultima_reserva"]["resultado"] == "concluida" and fim["usos"] >= 1
    assert client.post(f"/api/reservas/{a['token']}/concluir", headers=H).status_code == 404   # já concluída
    client.post(f"/api/reservas/{b['token']}/concluir", headers=H)


def test_reserva_so_com_api_secret(client):
    assert client.post("/api/reservas", json={"certificado": "8", "cliente": "x"}).status_code == 401
    assert client.post("/api/reservas", headers=H, json={"certificado": "77", "cliente": "x"}).status_code == 404


def test_fila_de_espera(client):
    a = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "robo-1"}).json()
    b = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "robo-2"}).json()
    resultado = {}

    def esperar():
        resultado["r"] = client.post("/api/reservas", headers=H,
                                     json={"certificado": "8", "cliente": "robo-3", "esperar_s": 20})

    t = threading.Thread(target=esperar)
    t.start()
    assert _esperar(lambda: client.get("/api/reservas", headers=H).json()["totais"]["esperando"] == 1, 10)
    fila = client.get("/api/sessions/8", headers=H).json()["esperando"]
    assert fila[0]["cliente"] == "robo-3" and fila[0]["posicao"] == 1
    client.post(f"/api/reservas/{a['token']}/concluir", headers=H)          # libera uma
    t.join(15)
    c = resultado["r"]
    try:
        assert c.status_code == 201, c.text
        assert c.json()["sessao"] == a["sessao"] and c.json()["esperou_s"] >= 0
    finally:
        for r in (b, c.json()):
            if r.get("token"):
                client.post(f"/api/reservas/{r['token']}/concluir", headers=H)


def test_espera_que_nao_consegue(client):
    toks = [client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": f"r{i}"}).json()["token"]
            for i in range(2)]
    t0 = time.time()
    r = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "atrasado", "esperar_s": 2})
    assert r.status_code == 409 and time.time() - t0 >= 1.5
    assert client.get("/api/reservas", headers=H).json()["totais"]["esperando"] == 0
    for t in toks:
        client.post(f"/api/reservas/{t}/concluir", headers=H)


def test_reservar_sessao_especifica(client):
    r = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "app", "sessao": 2})
    assert r.status_code == 201 and r.json()["sessao"] == 2
    de_novo = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "app", "sessao": 2})
    assert de_novo.status_code == 409 and "ocupada por 'app'" in de_novo.json()["error"]
    assert client.post("/api/reservas", headers=H,
                       json={"certificado": "8", "cliente": "app", "sessao": 4}).status_code == 409   # sem login
    client.post(f"/api/reservas/{r.json()['token']}/concluir", headers=H)


def test_renovar(client):
    a = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "longo", "duracao_s": 60}).json()
    assert a["duracao_s"] == 60
    r = client.post(f"/api/reservas/{a['token']}/renovar", headers=H, json={"duracao_s": 3600}).json()
    assert r["expira_em"] > a["expira_em"] and r["duracao_s"] == 3600
    assert client.get(f"/api/reservas/{a['token']}", headers=H).json()["expira_em"] == r["expira_em"]
    excesso = client.post(f"/api/reservas/{a['token']}/renovar", headers=H, json={"duracao_s": 10**7}).json()
    assert excesso["duracao_s"] == config.RESERVA_MAX_S
    assert client.post("/api/reservas/token-errado/renovar", headers=H).status_code == 404
    client.post(f"/api/reservas/{a['token']}/concluir", headers=H)


def test_concluir_como_invalida_e_com_cookies_novos(client):
    a = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "robo-z", "sessao": 1}).json()
    novos = [{**COOKIE_OK[0]}, {"name": "extra", "value": "1", "domain": "127.0.0.1", "path": "/"}]
    r = client.post(f"/api/reservas/{a['token']}/concluir", headers=H,
                    json={"cookies": novos, "local_storage": {"auth": "token-123", "x": "y"}}).json()
    assert r["status"] == "active"
    cred = client.get("/api/sessions/8/1/credenciais", headers=H).json()
    assert {c["name"] for c in cred["cookies"]} >= {"sessao", "extra"} and cred["local_storage"]["x"] == "y"

    b = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "robo-z", "sessao": 1}).json()
    r = client.post(f"/api/reservas/{b['token']}/concluir", headers=H,
                    json={"invalida": True, "motivo": "caiu no login do e-CAC"}).json()
    assert r["status"] == "inactive" and "robo-z" in r["motivo"] and "e-CAC" in r["motivo"]
    # Logar de novo traz de volta
    assert client.post("/api/sessions/8/1/cookies", headers=H, json=LOGIN_OK).json()["status"] == "active"


def test_liberar_a_forca(client):
    a = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "travado", "sessao": 1}).json()
    r = client.post("/api/sessions/8/1/liberar", headers=H)
    assert r.status_code == 200 and r.json()["status"] == "active"
    assert r.json()["ultima_reserva"]["resultado"] == "liberada"
    assert client.post(f"/api/reservas/{a['token']}/renovar", headers=H).status_code == 404   # perdeu o token
    # Verifica antes de entregar de novo; depois volta a ficar livre
    assert _esperar(lambda: _sessao(client, 8, 1)["livre"])
    assert client.post("/api/sessions/8/1/liberar", headers=H).status_code == 409             # não está ocupada


def test_reserva_vencida_volta(client):
    a = client.post("/api/reservas", headers=H, json={"certificado": "8", "cliente": "esquecido", "sessao": 2}).json()
    s = store.ler(8, 2)
    s["reserva"]["expira_em"] = "2000-01-01T00:00:00+00:00"            # simula o prazo vencido
    store.gravar(8, 2, s)
    assert _esperar(lambda: _sessao(client, 8, 2)["livre"])
    s = _sessao(client, 8, 2)
    assert s["ultima_reserva"]["resultado"] == "venceu" and s["last_check_at"]
    assert client.post(f"/api/reservas/{a['token']}/concluir", headers=H).status_code == 404


def test_apagar_login(client):
    client.post("/api/sessions/8/3/cookies", headers=H, json={**LOGIN_OK, "verificar": False})
    assert _sessao(client, 8, 3)["status"] == "active"
    r = client.delete("/api/sessions/8/3", headers=H).json()
    assert r["status"] == "sem_login"


def test_migra_formato_antigo(client):
    antigo = config.SESSIONS_DIR / "6.json"
    store.apagar(6, 1)
    antigo.write_text(json.dumps({"id": 6, "status": "inactive", "cookies": [{"name": "x"}], "recebidas": [1, 2]}))
    store.preparar_diretorios()
    s = store.ler(6, 1)
    assert s["sessao"] == 1 and s["status"] == "inactive" and "recebidas" not in s
    assert not antigo.exists() and antigo.with_suffix(".json.migrado").exists()
    store.apagar(6, 1)
