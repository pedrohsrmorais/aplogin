"""
test_web.py
===========
Interface web: página, entrada com SECRET_LOGIN (cookie assinado), proteção CSRF, rota de
credenciais fechada para a web e bloqueio por tentativas erradas.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import web  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def client():
    web._erros.clear()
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
    assert client.get("/api/sessions").status_code == 401


def test_secret_errado(client):
    r = client.post("/web/entrar", json={"nome": "Pedro", "secret": "errado"})
    assert r.status_code == 401 and "receita_web" not in r.cookies
    assert client.post("/web/entrar", json={"nome": "  ", "secret": "senha-web"}).status_code == 400
    web._erros.clear()


def test_entrar_e_usar_a_api(client):
    r = client.post("/web/entrar", json={"nome": "Pedro  Morais", "secret": "senha-web"})
    assert r.status_code == 200 and r.json()["nome"] == "Pedro Morais"
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert client.get("/web/eu").json()["nome"] == "Pedro Morais"
    assert client.get("/api/sessions").status_code == 200                     # leitura só com o cookie
    # mudança sem o header X-Web: recusada (CSRF)
    assert client.post("/api/sessions/1/1/liberar").status_code == 403
    r = client.post("/api/sessions/1/1/liberar", headers={"X-Web": "1"})
    assert r.status_code == 409                                                 # não está ocupada
    assert client.get("/api/reservas").status_code == 200                        # ver a fila: pode
    # cookies das sessões: só o app/automações (x-api-secret), nunca pela web
    assert client.get("/api/sessions/1/1/credenciais").status_code == 401
    assert client.post("/api/reservas", json={"certificado": "1", "cliente": "web"},
                       headers={"X-Web": "1"}).status_code == 401
    assert client.get("/api/sessions/1/1/credenciais", headers={"x-api-secret": "teste"}).status_code in (200, 409)


def test_cookie_adulterado(client):
    valido = client.cookies.get("receita_web")
    corpo, _, assinatura = valido.partition(".")
    client.cookies.set("receita_web", corpo[:-2] + "AA." + assinatura)
    assert client.get("/web/eu").status_code == 401
    client.cookies.set("receita_web", valido)
    assert client.get("/web/eu").status_code == 200


def test_sair(client):
    assert client.post("/web/sair").status_code == 200
    client.cookies.clear()
    assert client.get("/web/eu").status_code == 401


def test_bloqueio_por_tentativas(client):
    web._erros.clear()
    for _ in range(web.MAX_ERROS):
        assert client.post("/web/entrar", json={"nome": "X", "secret": "errado"}).status_code == 401
    r = client.post("/web/entrar", json={"nome": "X", "secret": "senha-web"})   # nem o certo passa
    assert r.status_code == 429
    web._erros.clear()
