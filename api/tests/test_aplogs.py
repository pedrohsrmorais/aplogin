"""
test_aplogs.py
==============
Integração com a aplogs: monta e envia heartbeat, logs, problemas e a fila de reservas para uma
aplogs falsa (servidor HTTP local que só guarda o que recebeu). Não abre navegador.
"""

import asyncio
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import aplogs, certificados, config, logs, store

RECEBIDO: list[tuple[str, dict, dict]] = []


class _FakeAplogs(BaseHTTPRequestHandler):
    def do_POST(self):
        corpo = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        RECEBIDO.append((self.path, {k.lower(): v for k, v in self.headers.items()}, corpo))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok": true}')

    def log_message(self, *a):
        pass


@pytest.fixture()
def fake_aplogs(monkeypatch):
    logs.configurar()                # log técnico em memória (o main.py faz isso no arranque)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeAplogs)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(config, "APLOGS_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(config, "APLOGS_KEY", "chave-teste")
    RECEBIDO.clear()
    aplogs._estado.update({"versao": "teste", "iniciado_em": "2026-11-10T12:00:00+00:00", "ultimo_log": 0,
                           "conectado": None})
    yield RECEBIDO
    srv.shutdown()


@pytest.fixture()
def sessoes_limpas():
    store.preparar_diretorios()
    for cert, n in certificados.todas_sessoes():
        store.apagar(cert["id"], n)
    yield
    for cert, n in certificados.todas_sessoes():
        store.apagar(cert["id"], n)


def _por_rota(rota):
    return [c for p, _h, c in RECEBIDO if p == f"/api/ingest/{rota}"]


def test_desligado_sem_configuracao(monkeypatch):
    monkeypatch.setattr(config, "APLOGS_URL", "")
    assert not aplogs.ativo()


def test_ciclo_completo(fake_aplogs, sessoes_limpas):
    login = {"cookies": [{"name": "x"}]}
    store.gravar(1, 1, {"status": "active", **login})
    store.gravar(1, 2, {"status": "busy", **login, "reserva": {"token": "segredo", "cliente": "robo-x",
                                                                "inicio": "2026-11-10T12:00:00+00:00",
                                                                "expira_em": "2999-01-01T00:00:00+00:00"}})
    store.gravar(1, 3, {"status": "inactive", **login, "motivo": "caiu no login"})
    store.gravar(2, 1, {"status": "inactive", **login, "motivo": "caiu no login"})
    asyncio.run(aplogs.ciclo_completo())

    hb = _por_rota("heartbeat")[0]
    assert hb["servico"] == "aplogin-sessoes-receita" and hb["nome"] == "Sessões Receita (aplogin)"
    assert hb["versao"] == "teste" and hb["intervalo_s"] == config.APLOGS_INTERVALO_S
    total = len(certificados.todas_sessoes())
    s = hb["dados"]["sessoes"]
    assert (s["total"], s["livres"], s["ocupadas"], s["inativas"]) == (total, 1, 1, 2)
    assert hb["status"] == "degradado"                       # há certificados sem nenhuma sessão
    assert hb["dados"]["reservas"][0]["cliente"] == "robo-x" and "token" not in hb["dados"]["reservas"][0]
    assert "segredo" not in json.dumps(RECEBIDO)             # o token da reserva nunca sai da API
    assert next(h for p, h, _c in RECEBIDO if p.endswith("heartbeat"))["x-api-key"] == "chave-teste"

    fila = _por_rota("filas")[0]["filas"][0]
    assert fila["nome"] == "reservas_sessoes" and fila["rodando"] == 1 and fila["workers"] == total

    prob = _por_rota("problemas")[0]
    assert "certificado:" in prob["sincronizar"]
    chaves = {p["chave"]: p for p in prob["problemas"]}
    assert chaves["certificado:1"]["severidade"] == "aviso"     # 1 livre + 1 ocupada: ainda funciona
    assert chaves["certificado:2"]["severidade"] == "erro"      # nenhuma utilizável
    assert "nenhuma sessão utilizável" in chaves["certificado:2"]["titulo"]


def test_tudo_ok(fake_aplogs, sessoes_limpas):
    for cert, n in certificados.todas_sessoes():
        store.gravar(cert["id"], n, {"status": "active", "cookies": [{"name": "x"}]})
    hb = aplogs.montar_heartbeat()
    assert hb["status"] == "ok" and aplogs.montar_problemas()["problemas"] == []


def test_logs_enviados_uma_vez(fake_aplogs):
    logging.getLogger("reservas").warning("teste de envio para a aplogs")
    asyncio.run(aplogs.ciclo_rapido())
    enviados = [l for lote in _por_rota("logs") for l in lote["logs"]]
    meu = [l for l in enviados if l["mensagem"] == "teste de envio para a aplogs"]
    assert meu and meu[0]["nivel"] == "WARNING" and meu[0]["modulo"] == "reservas" and "seq" not in meu[0]
    assert 0 < aplogs._estado["ultimo_log"] <= logs.ultimo_seq()   # o log "conectado" nasce no envio e vai no próximo ciclo
    RECEBIDO.clear()
    asyncio.run(aplogs.ciclo_rapido())
    assert not [l for lote in _por_rota("logs") for l in lote["logs"] if l["mensagem"] == "teste de envio para a aplogs"]


def test_sem_conexao_nao_quebra(monkeypatch):
    monkeypatch.setattr(config, "APLOGS_URL", "http://127.0.0.1:9")    # porta fechada
    monkeypatch.setattr(config, "APLOGS_KEY", "x")
    aplogs._estado["conectado"] = None
    asyncio.run(aplogs.ciclo_completo())
    asyncio.run(aplogs.ciclo_rapido())
    assert aplogs._estado["conectado"] is False and aplogs.situacao()["ultimo_erro"]


def test_heartbeat_tem_ip_da_vps_e_repositorio(monkeypatch, sessoes_limpas):
    monkeypatch.setattr(config, "APLOGS_IP", "")
    monkeypatch.setattr(config, "APLOGS_REPOSITORIO", "Grupo-Studio/aplogin")
    monkeypatch.setattr(config, "GIT_BRANCH", "portal-receitas-multi-sessions")
    monkeypatch.setattr(config, "GIT_COMMIT", "d95079dfc6c7a1b39ba2c668cfc0219d47afcef7")
    aplogs._estado["ip_visto"] = None
    aplogs.anotar_host("localhost:3068")                  # nome não conta
    aplogs.anotar_host("192.168.1.100:3068")              # o app/aprap chamou a API pelo IP da VPS
    hb = aplogs.montar_heartbeat()
    assert hb["host"] == hb["ip"] == "192.168.1.100"
    assert hb["repositorio"] == "Grupo-Studio/aplogin" and hb["branch"] == "portal-receitas-multi-sessions"
    assert hb["chave"]["ip"] == "192.168.1.100" and hb["chave"]["ip_origem"] == "host da requisição"
    assert hb["dados"]["chave"] == {"ip": "192.168.1.100", "repositorio": "Grupo-Studio/aplogin",
                                    "branch": "portal-receitas-multi-sessions", "commit": "d95079dfc6c7"}
    monkeypatch.setattr(config, "APLOGS_IP", "192.168.1.150")   # o .env manda
    assert aplogs.montar_heartbeat()["chave"]["ip"] == "192.168.1.150"
    aplogs._estado["ip_visto"] = None


def test_certificados_tem_id_banco():
    # o aprap liga cada certificado a cnpj_certificados por esse id
    assert certificados.identificacao(certificados.obter(1))["id_banco"] == 7
