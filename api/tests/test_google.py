"""
test_google.py
==============
Sessões Google (/api/google/...) contra a réplica local (mock_receita.py, página inicial "/"):
captura nova e recaptura, lista livre com limite, verificação, reservas (fila, renovação, conclusão,
inválida, vencimento, liberação), permissões, e a INJEÇÃO: a reserva Google, aberta exatamente como
a de certificado (storage_state + init script do sessionStorage), entrega ao portal o mesmo cookie,
localStorage e sessionStorage da captura. Confere também que as sessões de certificado não mudam.
"""

import shutil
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

from app import certificados, config, google_store, store  # noqa: E402
from app.main import app  # noqa: E402
from conftest import apusers  # noqa: E402

H = {"x-api-secret": "teste"}
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
COOKIE = [{"name": "visitante", "value": "capturado", "domain": "127.0.0.1", "path": "/", "expires": -1,
           "httpOnly": False, "secure": False, "sameSite": "Lax"}]
CAPTURA = {"cookies": COOKIE, "origin": BASE, "local_storage": {"preferencia": "escura"},
           "session_storage": {"aba": "inicio"}, "user_agent": UA, "url": BASE + "/", "maquina": "PC-TESTE"}


@pytest.fixture(scope="module")
def client():
    shutil.rmtree(config.GOOGLE_DIR, ignore_errors=True)
    store.preparar_diretorios()
    for cert, n in certificados.todas_sessoes():
        store.apagar(cert["id"], n)
    apusers("/_mock/limpar", {})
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


def _esperar(condicao, segundos=30):
    fim = time.time() + segundos
    while time.time() < fim:
        if condicao():
            return True
        time.sleep(0.25)
    return False


def _sessao(client, n):
    return client.get(f"/api/google/sessoes/{n}", headers=H).json()


def _apagar_todas(client):
    for s in client.get("/api/google/sessoes", headers=H).json()["sessoes"]:
        if s["status"] == "busy":
            client.post(f"/api/google/sessoes/{s['sessao']}/liberar", headers=H)
            _esperar(lambda: _sessao(client, s["sessao"])["status"] != "busy" and not _sessao(client, s["sessao"])["verificando"])
        client.delete(f"/api/google/sessoes/{s['sessao']}", headers=H)


# ── Sessões ───────────────────────────────────────────────────────────────────

def test_health_e_autenticacao(client):
    r = client.get("/api/health").json()
    assert "sessoes_google" in r["recursos"] and r["versao"] == "3.2.0"
    assert r["sessoes_google"] == {"limite": 30, "url": BASE + "/"}
    assert client.get("/api/google/sessoes").status_code == 401
    assert client.post("/api/google/reservas", json={"cliente": "x"}).status_code == 401
    vazia = client.get("/api/google/sessoes", headers=H).json()
    assert vazia["sessoes"] == [] and vazia["contagem"]["total"] == 0 and vazia["limite"] == 30


def test_criar_verifica_e_guarda_a_captura(client):
    r = client.post("/api/google/sessoes", headers=H, json=CAPTURA)
    assert r.status_code == 201, r.text
    s = r.json()
    assert s["sessao"] == 1 and s["status"] == "active" and s["livre"], s
    assert s["url"] == BASE + "/" and s["last_check_at"] and s["motivo"] is None
    assert s["capturada_por"] == "automação (x-api-secret) · PC-TESTE"
    salvo = google_store.ler(1)
    assert any(c["name"] == "visitante" and c["value"] == "capturado" for c in salvo["cookies"])
    assert salvo["local_storage"]["preferencia"] == "escura"     # a visita guardou o storage renovado
    assert salvo["local_storage"]["visitas"] == "1"
    assert salvo["session_storage"]["aba"] == "inicio" and salvo["user_agent"] == UA
    assert "Serviços da Receita Federal" in client.get("/api/google/sessoes/1/html", headers=H).text
    assert client.post("/api/google/sessoes", headers=H, json={**CAPTURA, "cookies": []}).status_code == 422
    assert client.get("/api/google/sessoes/99", headers=H).status_code == 404


def test_pagina_recusada_fica_inativa_e_recriar_reativa(client):
    r = client.post("/api/google/sessoes", headers=H, json={**CAPTURA, "url": BASE + "/bloqueado"}).json()
    assert r["sessao"] == 2 and r["status"] == "inactive" and "HTTP 403" in r["motivo"]
    r = client.post("/api/google/sessoes/2/cookies", headers=H, json=CAPTURA).json()
    assert r["sessao"] == 2 and r["status"] == "active"
    assert client.post("/api/google/sessoes/2/status", headers=H).json()["status"] == "active"
    todas = client.post("/api/google/sessoes/status", headers=H).json()
    assert todas["contagem"]["livres"] == 2 and todas["contagem"]["total"] == 2


def test_credenciais_tem_o_formato_das_sessoes_de_certificado(client):
    c = client.get("/api/google/sessoes/1/credenciais", headers=H).json()
    for campo in ("url", "url_verificacao", "cookies", "origin", "local_storage", "session_storage", "user_agent"):
        assert campo in c, campo
    assert set(c["cookies"][0]) >= {"name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite"}
    assert c["url"] == BASE + "/" and c["origin"] == BASE


# ── Reservas ──────────────────────────────────────────────────────────────────

def test_reservar_reveza_e_fila_de_espera(client):
    a = client.post("/api/google/reservas", headers=H, json={"cliente": "robo-a"})
    assert a.status_code == 201, a.text
    a = a.json()
    assert a["tipo"] == "google" and a["token"] and a["cookies"] and a["user_agent"] == UA
    b = client.post("/api/google/reservas", headers=H, json={"cliente": "robo-b"}).json()
    assert {a["sessao"], b["sessao"]} == {1, 2}                 # reveza: a menos usada primeiro
    r = client.post("/api/google/reservas", headers=H, json={"cliente": "robo-c"})
    assert r.status_code == 409 and "Nenhuma sessão Google livre" in r.json()["error"]

    resultado = {}
    t = threading.Thread(target=lambda: resultado.update(
        r=client.post("/api/google/reservas", headers=H, json={"cliente": "robo-c", "esperar_s": 20})))
    t.start()
    assert _esperar(lambda: client.get("/api/google/reservas", headers=H).json()["totais"]["esperando"] == 1)
    visao = client.get("/api/google/reservas", headers=H).json()
    assert visao["esperando"][0]["cliente"] == "robo-c" and "token" not in visao["reservas"][0]
    assert client.post(f"/api/google/reservas/{a['token']}/concluir", headers=H, json={}).json()["status"] == "active"
    t.join(25)
    c = resultado["r"].json()
    assert resultado["r"].status_code == 201 and c["sessao"] == a["sessao"] and c["esperou_s"] > 0

    assert client.get(f"/api/google/reservas/{c['token']}", headers=H).json()["sessao"] == c["sessao"]
    ren = client.post(f"/api/google/reservas/{c['token']}/renovar", headers=H, json={"duracao_s": 600}).json()
    assert ren["duracao_s"] == 600 and ren["tipo"] == "google"
    assert client.post(f"/api/google/sessoes/{c['sessao']}/status", headers=H).status_code == 409   # ocupada
    assert client.delete(f"/api/google/sessoes/{c['sessao']}", headers=H).status_code == 409
    assert client.post(f"/api/google/sessoes/{c['sessao']}/cookies", headers=H, json=CAPTURA).status_code == 409

    fim = client.post(f"/api/google/reservas/{c['token']}/concluir", headers=H,
                      json={"invalida": True, "motivo": "portal pediu captcha"}).json()
    assert fim["status"] == "inactive" and "portal pediu captcha" in fim["motivo"]
    assert client.post(f"/api/google/reservas/{c['token']}/concluir", headers=H).status_code == 404
    client.post(f"/api/google/reservas/{b['token']}/concluir", headers=H, json={})
    client.post(f"/api/google/sessoes/{c['sessao']}/cookies", headers=H, json=CAPTURA)


def test_sessao_especifica_liberar_e_vencimento(client):
    r = client.post("/api/google/reservas", headers=H, json={"cliente": "robo", "sessao": 2}).json()
    assert r["sessao"] == 2
    assert client.post("/api/google/reservas", headers=H, json={"cliente": "x", "sessao": 2}).status_code == 409
    lib = client.post("/api/google/sessoes/2/liberar", headers=H).json()
    assert lib["status"] == "active" and lib["ultima_reserva"]["resultado"] == "liberada"
    assert _esperar(lambda: not _sessao(client, 2)["verificando"])     # verificada antes de voltar

    r = client.post("/api/google/reservas", headers=H, json={"cliente": "travou", "sessao": 1}).json()
    s = google_store.ler(1)
    s["reserva"]["expira_em"] = "2020-01-01T00:00:00+00:00"
    google_store.gravar(1, s)
    assert _esperar(lambda: _sessao(client, 1)["status"] == "active" and not _sessao(client, 1)["verificando"])
    assert _sessao(client, 1)["ultima_reserva"]["resultado"] == "venceu"


def test_injecao_igual_a_das_sessoes_de_certificado(client):
    """O robô abre a reserva Google com o MESMO código do exemplo do api/README.md (sessões de certificado):
    o portal recebe o cookie, o localStorage e o sessionStorage da captura."""
    import json

    from playwright.sync_api import sync_playwright

    s = client.post("/api/google/reservas", headers=H, json={"cliente": "robo-injecao"}).json()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(executable_path=config.CHROMIUM_PATH, args=["--no-sandbox"])
            ctx = browser.new_context(user_agent=s["user_agent"], storage_state={
                "cookies": s["cookies"],
                "origins": [{"origin": s["origin"],
                             "localStorage": [{"name": k, "value": v} for k, v in s["local_storage"].items()]}]})
            ctx.add_init_script("""(d => { for (const [k, v] of Object.entries(d))
                if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })(%s)"""
                                % json.dumps(s["session_storage"]))
            page = ctx.new_page()
            page.goto(s["url"])
            estado = json.loads(page.locator("#estado").inner_text())
            ua = page.evaluate("navigator.userAgent")
            browser.close()
    finally:
        client.post(f"/api/google/reservas/{s['token']}/concluir", headers=H, json={})
    assert estado == {"visitante": "capturado", "preferencia": "escura", "aba": "inicio"}
    assert ua == UA


# ── Lista livre, limite, permissões e isolamento ──────────────────────────────

def test_apagar_libera_o_id_e_limite(client, monkeypatch):
    assert client.delete("/api/google/sessoes/1", headers=H).json()["apagada"] is True
    assert client.get("/api/google/sessoes/1", headers=H).status_code == 404
    assert client.post("/api/google/sessoes", headers=H, json={**CAPTURA, "verificar": False}).json()["sessao"] == 1
    monkeypatch.setattr(config, "GOOGLE_MAX_SESSOES", 2)
    r = client.post("/api/google/sessoes", headers=H, json=CAPTURA)
    assert r.status_code == 409 and "limite" in r.json()["error"]


def test_permissoes_por_papel(client):
    def entrar(nome):
        r = client.post("/api/auth/login", json={"email": f"{nome}@exemplo.test", "senha": f"senha-{nome}"})
        return {"Authorization": f"Bearer {r.json()['access_token']}"}
    vera, ana = entrar("vera"), entrar("ana")                   # visualizador, operador
    assert client.get("/api/google/sessoes", headers=vera).status_code == 200
    r = client.post("/api/google/sessoes", headers=vera, json=CAPTURA)
    assert r.status_code == 403 and r.json()["codigo"] == "sem_permissao"
    assert client.post("/api/google/sessoes/2/status", headers=vera).status_code == 403
    assert client.post("/api/google/sessoes/2/status", headers=ana).status_code == 200
    assert client.delete("/api/google/sessoes/2", headers=ana).status_code == 403        # só gestor apaga
    assert client.get("/api/google/sessoes/2/credenciais", headers=ana).status_code == 403
    r = client.post("/api/google/sessoes/2/cookies", headers=ana, json=CAPTURA).json()
    assert r["capturada_por"].startswith("Ana Operadora")
    u = client.post("/api/google/reservas", headers=ana, json={"cliente": "Usar", "sessao": 2}).json()
    assert u["cliente"] == "Ana Operadora (Usar)"
    client.post(f"/api/google/reservas/{u['token']}/concluir", headers=ana, json={})


def test_sessoes_de_certificado_nao_mudam(client):
    certs = client.get("/api/sessions", headers=H).json()
    assert certs["totais"]["total"] == 9 * 5 and certs["totais"]["livres"] == 0
    r = client.post("/api/reservas", headers=H, json={"certificado": "1", "cliente": "robo"})
    assert r.status_code == 409                                  # nunca entrega uma sessão Google
    assert client.get("/api/reservas", headers=H).json()["totais"]["ocupadas"] == 0
    assert not list(config.SESSIONS_DIR.rglob("*.json"))        # nada gravado nas sessões de certificado
    _apagar_todas(client)
