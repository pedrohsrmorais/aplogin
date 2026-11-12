"""
test_acesso.py
==============
Login central (apusers) pelo APP DESKTOP: login sem chave nenhuma no app, token Bearer, renovação,
permissões por papel, "Usar sessão" com o nome da pessoa, ações registradas pela API, tempo de tela
e presença repassados, papéis declarados ao subir, apusers fora do ar e automações intactas.
"""

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import acesso, store  # noqa: E402
from app.apusers_client import ApUsers  # noqa: E402
from app.main import app  # noqa: E402
from conftest import apusers  # noqa: E402

COOKIE_OK = [{"name": "sessao", "value": "valida", "domain": "127.0.0.1", "path": "/", "expires": -1,
              "httpOnly": True, "secure": False, "sameSite": "Lax"}]


@pytest.fixture(scope="module")
def client():
    apusers("/_mock/limpar", {})
    with TestClient(app) as c:
        yield c


def entrar(client, nome: str) -> dict:
    r = client.post("/api/auth/login", json={"email": f"{nome}@exemplo.test", "senha": f"senha-{nome}"})
    assert r.status_code == 200, r.text
    return r.json()


def B(sessao: dict) -> dict:
    return {"Authorization": f"Bearer {sessao['access_token']}"}


def esvaziar_fila():
    """Manda agora o que está na fila de atividade (em produção vai a cada 5 s)."""
    acesso.cliente().descarregar()
    return apusers("/_mock/estado")


def test_ao_subir_declara_os_papeis_no_apusers(client):
    for _ in range(50):
        if apusers("/_mock/estado")["papeis"]:
            break
        time.sleep(0.1)
    assert [p["role"] for p in apusers("/_mock/estado")["papeis"]] == ["visualizador", "operador", "gestor"]
    assert client.get("/api/health").json()["login_central"] == {"configurado": True}


def test_login_do_app_devolve_token_e_permissoes(client):
    s = entrar(client, "ana")
    assert s["access_token"] and s["refresh_token"] and s["expires_in"] == 900
    assert s["usuario"] == {"id": "u-ana", "email": "ana@exemplo.test", "nome": "Ana Operadora", "papel": "operador",
                            "permissoes": ["liberar", "logar", "usar", "ver", "verificar"], "origem": "app"}
    assert apusers("/_mock/estado")["ips"][-1] == "testclient", "o IP de quem está no app vai para o apusers"
    eu = client.get("/api/eu", headers=B(s)).json()
    assert eu["usuario"]["papel"] == "operador" and len(eu["papeis"]) == 3


def test_erros_de_login(client):
    r = client.post("/api/auth/login", json={"email": "ana@exemplo.test", "senha": "errada"})
    assert r.status_code == 401 and r.json()["codigo"] == "credenciais_invalidas"
    r = client.post("/api/auth/login", json={"email": "bruno@exemplo.test", "senha": "senha-bruno"})
    assert r.status_code == 403 and r.json()["codigo"] == "acesso_restrito" and r.json()["pedido"]["id"] == 7
    r = client.post("/api/auth/login", json={"email": "paula@exemplo.test", "senha": "senha-paula"})
    assert r.status_code == 403 and r.json()["codigo"] == "usuario_pendente"


def test_sem_login_nada_aparece(client):
    for metodo, rota in [("GET", "/api/sessions"), ("GET", "/api/reservas"), ("GET", "/api/logs"),
                         ("GET", "/api/certificados"), ("GET", "/api/sessions/1/1"), ("GET", "/api/eu")]:
        assert client.request(metodo, rota).status_code == 401, rota
    r = client.get("/api/sessions", headers={"Authorization": "Bearer inventado"})
    assert r.status_code == 401 and r.json()["codigo"] == "token_invalido"


def test_permissoes_por_papel(client):
    vera, ana, gil, sem = (entrar(client, n) for n in ("vera", "ana", "gil", "sem"))
    assert sem["usuario"]["papel"] == "visualizador", "acesso sem papel = só ver (PAPEL_PADRAO)"
    # visualizador: vê, mas não verifica nem libera
    assert client.get("/api/sessions", headers=B(vera)).status_code == 200
    r = client.post("/api/sessions/1/1/liberar", headers=B(vera))
    assert r.status_code == 403 and r.json()["codigo"] == "sem_permissao" and r.json()["papel"] == "visualizador"
    assert client.post("/api/sessions/1/status", headers=B(vera)).status_code == 403
    # operador: libera (409 = passou da permissão; a sessão não está ocupada), mas não apaga login
    assert client.post("/api/sessions/1/1/liberar", headers=B(ana)).status_code == 409
    assert client.delete("/api/sessions/1/1", headers=B(ana)).status_code == 403
    assert client.get("/api/sessions/1/1/credenciais", headers=B(ana)).status_code == 403
    # gestor: apaga e vê credenciais pelo app (409 = sem login salvo)
    assert client.delete("/api/sessions/1/1", headers=B(gil)).status_code == 200
    assert client.get("/api/sessions/1/1/credenciais", headers=B(gil)).status_code == 409


def test_usar_sessao_pelo_app_com_o_nome_da_pessoa(client):
    store.gravar(2, 1, {"id": 2, "sessao": 1, "status": "active", "cookies": COOKIE_OK, "origin": "http://127.0.0.1",
                        "logged_in_at": store.agora_iso(), "last_check_at": store.agora_iso()})
    vera, ana = entrar(client, "vera"), entrar(client, "ana")
    pedido = {"certificado": "2", "sessao": 1, "cliente": "app, MAQ-01", "duracao_s": 600}
    assert client.post("/api/reservas", json=pedido, headers=B(vera)).status_code == 403   # visualizador não usa
    r = client.post("/api/reservas", json=pedido, headers=B(ana))
    assert r.status_code == 201, r.text
    reserva = r.json()
    assert reserva["cliente"] == "Ana Operadora (app, MAQ-01)" and reserva["cookies"]
    assert client.post(f"/api/reservas/{reserva['token']}/renovar", json={"duracao_s": 600}, headers=B(ana)).status_code == 200
    assert client.post(f"/api/reservas/{reserva['token']}/concluir", json={}, headers=B(ana)).status_code == 200
    eventos = [e for e in esvaziar_fila()["eventos"] if e["user_id"] == "u-ana"]
    acoes = [e["name"] for e in eventos if e["type"] == "acao"]
    assert "usar_sessao" in acoes and "devolver_sessao" in acoes
    usar = next(e for e in eventos if e["name"] == "usar_sessao")
    assert usar["metadata"] == {"origem": "app", "certificado": 2, "sessao": 1}
    assert "Ana" not in str([e for e in esvaziar_fila()["eventos"] if e["user_id"] != "u-ana"])


def test_acoes_das_pessoas_sao_registradas_pela_api(client):
    ana = entrar(client, "ana")
    client.post("/api/sessions/1/1/liberar", headers=B(ana))                     # 409: não registra
    client.get("/api/sessions", headers=B(ana))                                  # leitura: não registra
    gil = entrar(client, "gil")
    client.delete("/api/sessions/3/2", headers=B(gil))
    nomes = [(e["user_id"], e["name"]) for e in esvaziar_fila()["eventos"] if e["type"] == "acao"]
    assert ("u-gil", "apagar_login") in nomes
    assert ("u-ana", "liberar_sessao") not in nomes, "ação que falhou não conta"


def test_atividade_do_app_repassada_sem_traducao(client):
    vera = entrar(client, "vera")
    r = client.post("/api/atividade", headers=B(vera), json={
        "events": [{"type": "tela", "name": "Sessões", "duration_ms": 90_000, "metadata": {"modulo": "Gerenciador"}},
                   {"type": "acao", "name": "exportou_lista", "detail": "CSV"}],
        "presence": {"screen": "Reservas", "activity": "Olhando a fila", "status": "ativo"}})
    assert r.status_code == 200 and r.json()["recebidos"] == 2
    time.sleep(0.3)                                                            # presença vai em segundo plano
    e = esvaziar_fila()
    tela = next(x for x in e["eventos"] if x["user_id"] == "u-vera" and x["type"] == "tela")
    assert tela["name"] == "Sessões" and tela["duration_ms"] == 90_000
    assert tela["metadata"] == {"modulo": "Gerenciador", "origem": "app"}
    assert {"user_id": "u-vera", "screen": "Reservas", "activity": "Olhando a fila", "status": "ativo"} in e["presencas"]
    r = client.post("/api/atividade", headers=B(vera), json={"events": [{"type": "invalido", "name": "x"}]})
    assert r.status_code == 422
    assert client.post("/api/atividade", headers={"x-api-secret": "teste"}, json={}).status_code == 403


def test_token_vencido_renovacao_e_reuso(client):
    ana = entrar(client, "ana")
    apusers("/_mock/expirar", {"email": "ana@exemplo.test"})
    acesso.cliente()._cache.clear()
    r = client.get("/api/sessions", headers=B(ana))
    assert r.status_code == 401 and r.json()["codigo"] == "token_expirado"
    novo = client.post("/api/auth/refresh", json={"refresh_token": ana["refresh_token"]}).json()
    assert client.get("/api/sessions", headers=B(novo)).status_code == 200
    r = client.post("/api/auth/refresh", json={"refresh_token": ana["refresh_token"]})
    assert r.status_code == 401 and r.json()["codigo"] == "sessao_encerrada"


def test_troca_de_papel_e_revogacao_valem_sem_o_app(client):
    vera = entrar(client, "vera")
    assert client.post("/api/sessions/1/status", headers=B(vera)).status_code == 403
    apusers("/_mock/papel", {"email": "vera@exemplo.test", "role": "operador"})
    acesso.cliente()._cache.clear()                                            # em produção: até 30 s
    assert client.get("/api/eu", headers=B(vera)).json()["usuario"]["papel"] == "operador"
    apusers("/_mock/papel", {"email": "vera@exemplo.test", "role": "visualizador"})
    apusers("/_mock/revogar", {"email": "vera@exemplo.test"})
    acesso.cliente()._cache.clear()
    r = client.get("/api/sessions", headers=B(vera))
    assert r.status_code == 403 and r.json()["codigo"] == "acesso_restrito"


def test_logout_e_cadastro(client):
    gil = entrar(client, "gil")
    assert client.post("/api/auth/logout", headers=B(gil)).status_code == 200
    time.sleep(0.3)
    e = apusers("/_mock/estado")
    assert "gil@exemplo.test" in e["logouts"]
    assert {"user_id": "u-gil", "screen": None, "activity": None, "status": "saiu"} in e["presencas"]
    r = client.post("/api/auth/cadastro", json={"email": "Nova@Exemplo.test", "nome": "Nova Pessoa",
                                                "senha": "senha-nova-1", "area": "Fiscal", "justificativa": "Entrei agora"})
    assert r.status_code == 202 and r.json()["pending"] is True
    cad = apusers("/_mock/estado")["cadastros"][-1]
    assert cad["email"] == "nova@exemplo.test" and cad["area"] == "Fiscal" and cad["justification"] == "Entrei agora"
    assert client.post("/api/auth/cadastro", json={"email": "x@y", "nome": "X", "senha": "curta"}).status_code == 422


def test_automacoes_seguem_iguais(client):
    H = {"x-api-secret": "teste"}
    assert client.get("/api/sessions", headers=H).status_code == 200
    assert client.get("/api/sessions/1/1/credenciais", headers=H).status_code in (200, 409)
    assert client.get("/api/eu", headers=H).status_code == 403


def test_apusers_fora_do_ar(client, monkeypatch):
    monkeypatch.setattr(acesso, "_cliente", ApUsers("http://127.0.0.1:9", "aps_x", timeout=1))
    r = client.post("/api/auth/login", json={"email": "ana@exemplo.test", "senha": "senha-ana"})
    assert r.status_code == 503 and r.json()["codigo"] == "login_central_fora"
    r = client.get("/api/sessions", headers={"Authorization": "Bearer at-qualquer"})
    assert r.status_code == 503
    assert client.get("/api/sessions", headers={"x-api-secret": "teste"}).status_code == 200, \
        "as automações não dependem do apusers"


def test_chave_do_servico_recusada(client, monkeypatch):
    from conftest import APUSERS
    monkeypatch.setattr(acesso, "_cliente", ApUsers(APUSERS, "aps_errada", timeout=2))
    r = client.post("/api/auth/login", json={"email": "ana@exemplo.test", "senha": "senha-ana"})
    assert r.status_code == 503 and r.json()["codigo"] == "login_central_mal_configurado"
