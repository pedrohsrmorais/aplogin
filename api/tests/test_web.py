"""
test_web.py
===========
Interface web: página, entrada pelo login central (apusers), sessão guardada no servidor (cookie só
com um id assinado), renovação do token, proteção CSRF, rotas de cookies fechadas para a web e saída.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import acesso  # noqa: E402
from app.main import app  # noqa: E402
from conftest import apusers  # noqa: E402

W = {"X-Web": "1"}


@pytest.fixture(scope="module")
def client():
    apusers("/_mock/limpar", {})
    with TestClient(app) as c:
        yield c


def test_pagina_e_arquivos(client):
    r = client.get("/")
    assert r.status_code == 200 and "Sessões da Receita Federal" in r.text
    assert client.get("/web/app.js").status_code == 200
    assert client.get("/web/estilo.css").status_code == 200
    assert client.get("/web/../main.py").status_code == 404
    assert client.get("/web/qualquer.txt").status_code == 404


def test_sem_entrar_nao_acessa(client):
    assert client.get("/web/eu").status_code == 401
    r = client.get("/api/sessions")
    assert r.status_code == 401 and r.json()["codigo"] == "nao_autenticado"


def test_senha_errada_e_sem_acesso(client):
    r = client.post("/web/entrar", json={"email": "ana@exemplo.test", "senha": "errada"})
    assert r.status_code == 401 and r.json()["codigo"] == "credenciais_invalidas" and "receita_web" not in r.cookies
    r = client.post("/web/entrar", json={"email": "bruno@exemplo.test", "senha": "senha-bruno"})
    assert r.status_code == 403 and r.json()["codigo"] == "acesso_restrito"
    assert "administrador" in r.json()["error"] and r.json()["pedido"]["status"] == "pendente"
    r = client.post("/web/entrar", json={"email": "paula@exemplo.test", "senha": "senha-paula"})
    assert r.status_code == 403 and r.json()["codigo"] == "usuario_pendente"
    assert client.post("/web/entrar", json={"email": " ", "senha": "x"}).status_code == 400


def test_entrar_e_usar_a_api(client):
    r = client.post("/web/entrar", json={"email": "Ana@Exemplo.test", "senha": "senha-ana"})
    assert r.status_code == 200, r.text
    u = r.json()["usuario"]
    assert u["nome"] == "Ana Operadora" and u["papel"] == "operador" and "verificar" in u["permissoes"]
    cookie = r.headers["set-cookie"]
    assert "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    assert "at-" not in cookie and "apr_" not in cookie, "os tokens do apusers não vão para o navegador"
    assert client.get("/web/eu").json()["usuario"]["email"] == "ana@exemplo.test"
    assert client.get("/api/sessions").status_code == 200                     # leitura só com o cookie
    # mudança sem o header X-Web: recusada (CSRF)
    assert client.post("/api/sessions/1/1/liberar").status_code == 403
    r = client.post("/api/sessions/1/1/liberar", headers=W)
    assert r.status_code == 409                                                 # pode liberar, mas não está ocupada
    assert client.get("/api/reservas").status_code == 200                        # ver a fila: pode
    # cookies das sessões: só o app e as automações, nunca pela web
    r = client.get("/api/sessions/1/1/credenciais")
    assert r.status_code == 403 and r.json()["codigo"] in ("so_app", "sem_permissao")
    r = client.post("/api/reservas", json={"certificado": "1", "cliente": "web"}, headers=W)
    assert r.status_code == 403 and r.json()["codigo"] == "so_app"
    assert client.get("/api/sessions/1/1/credenciais", headers={"x-api-secret": "teste"}).status_code in (200, 409)


def test_papel_limita_os_botoes(client):
    r = client.delete("/api/sessions/1/1", headers=W)                          # apagar é do gestor
    assert r.status_code == 403 and r.json()["codigo"] == "sem_permissao" and "operador" in r.json()["error"]


def test_token_vencido_renova_sozinho_uma_vez(client):
    apusers("/_mock/expirar", {"email": "ana@exemplo.test"})
    acesso.cliente()._cache.clear()
    antes = apusers("/_mock/estado")["refresh_usados"]
    assert client.get("/api/sessions").status_code == 200
    assert client.get("/api/reservas").status_code == 200
    assert apusers("/_mock/estado")["refresh_usados"] == antes + 1, "renova uma vez e guarda o token novo"


def test_cookie_adulterado(client):
    valido = client.cookies.get("receita_web")
    corpo, _, assinatura = valido.partition(".")
    client.cookies.set("receita_web", corpo[:-2] + "AA." + assinatura)
    assert client.get("/web/eu").status_code == 401
    client.cookies.set("receita_web", valido)
    assert client.get("/web/eu").status_code == 200


def test_acesso_revogado_derruba_a_sessao_web(client):
    apusers("/_mock/revogar", {"email": "ana@exemplo.test"})
    acesso.cliente()._cache.clear()
    r = client.get("/api/sessions")
    assert r.status_code == 403 and r.json()["codigo"] == "acesso_restrito"
    assert client.get("/web/eu").status_code == 401, "a sessão web foi descartada"
    client.cookies.clear()


def test_sair(client):
    assert client.post("/web/entrar", json={"email": "vera@exemplo.test", "senha": "senha-vera"}).status_code == 200
    assert client.post("/web/sair").status_code == 200
    assert "vera@exemplo.test" in apusers("/_mock/estado")["logouts"]
    client.cookies.clear()
    assert client.get("/web/eu").status_code == 401


def test_download_do_app_desktop(client):
    from app import config

    exe = config.APP_DESKTOP_DIR / config.APP_DESKTOP_ARQUIVO
    exe.unlink(missing_ok=True)
    client.cookies.clear()
    # sem entrar: nada
    assert client.get("/web/download/info").status_code == 401
    assert client.get("/web/download/receita_app.exe").status_code == 401
    # visualizador (o papel mais baixo) entra; sem o .exe publicado, o botão fica desligado
    assert client.post("/web/entrar", json={"email": "vera@exemplo.test", "senha": "senha-vera"}).status_code == 200
    assert client.get("/web/download/info").json() == {"ok": True, "disponivel": False, "arquivo": "receita_app.exe"}
    r = client.get("/web/download/receita_app.exe")
    assert r.status_code == 404 and r.json()["codigo"] == "app_indisponivel"
    # publicado: info com tamanho e o download devolve o arquivo como anexo
    conteudo = b"MZ" + b"\x00" * 2048
    exe.write_bytes(conteudo)
    info = client.get("/web/download/info").json()
    assert info["disponivel"] and info["arquivo"] == "receita_app.exe" and info["tamanho"] == len(conteudo)
    assert info["atualizado_em"]
    r = client.get("/web/download/receita_app.exe")
    assert r.status_code == 200 and r.content == conteudo
    assert 'filename="receita_app.exe"' in r.headers["content-disposition"]
    assert r.headers["cache-control"] == "no-store"
    # o download vai para o histórico da pessoa no apusers
    acesso.cliente().descarregar()
    acoes = [e for e in apusers("/_mock/estado")["eventos"] if e.get("user_id") == "u-vera" and e.get("type") == "acao"]
    assert any(e["name"] == "baixar_app" for e in acoes)
    # nome fixo: nada da URL vira caminho no disco
    assert client.get("/web/download/..%2Fweb_chave").status_code == 404
    assert client.get("/web/download/outro.exe").status_code == 404
    assert client.get("/").text.count('id="btn-download"') == 1
    client.post("/web/sair")
    client.cookies.clear()
