"""
test_aplogs.py
==============
Integração com a aplogs: monta e envia heartbeat, logs, problemas, jobs e filas para uma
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
                           "jobs_enviados": {}, "conectado": None})
    yield RECEBIDO
    srv.shutdown()


def _por_rota(rota):
    return [c for p, _h, c in RECEBIDO if p == f"/api/ingest/{rota}"]


def test_desligado_sem_configuracao(monkeypatch):
    monkeypatch.setattr(config, "APLOGS_URL", "")
    assert not aplogs.ativo()


def test_ciclo_completo(fake_aplogs):
    store.preparar_diretorios()
    store.gravar(1, {"id": 1, "status": "active", "cookies": [{"name": "x"}]})
    store.gravar(2, {"id": 2, "status": "inactive", "motivo": "caiu no login", "last_check_at": "2026-11-10T11:00:00Z"})
    store._caminho(9).unlink(missing_ok=True)           # 9 = nunca logou
    ativas = sum(store.ler(c["id"]).get("status") == "active" for c in certificados.listar())
    asyncio.run(aplogs.ciclo_completo())

    hb = _por_rota("heartbeat")[0]
    assert hb["servico"] == "rpa-procuracoes-eletronicas" and hb["nome"] == "RPA Procurações Eletrônicas"
    assert hb["status"] == "ok" and hb["versao"] == "teste" and hb["intervalo_s"] == config.APLOGS_INTERVALO_S
    assert hb["dados"]["sessoes"]["ativas"] == ativas and f"{ativas}/9" in hb["mensagem"]
    assert "rpa_proc" in hb["dados"] and "fila_cnpj" in hb["dados"]
    assert next(h for p, h, _c in RECEBIDO if p.endswith("heartbeat"))["x-api-key"] == "chave-teste"

    fila = _por_rota("filas")[0]["filas"][0]
    assert fila["nome"] == "busca_cnpj" and fila["workers"] == config.CONSULTA_WORKERS

    prob = _por_rota("problemas")[0]
    assert prob["sincronizar"] == ["sessao:", "rpa_proc:"]
    chaves = {p["chave"]: p for p in prob["problemas"]}
    assert "sessao:1" not in chaves
    assert chaves["sessao:2"]["titulo"].startswith("Sessão inativa") and "caiu no login" in chaves["sessao:2"]["descricao"]
    assert chaves["sessao:9"]["titulo"].startswith("Sem login")


def test_logs_enviados_uma_vez(fake_aplogs):
    logging.getLogger("rpa_proc").warning("teste de envio para a aplogs")
    asyncio.run(aplogs.ciclo_rapido())
    enviados = [l for lote in _por_rota("logs") for l in lote["logs"]]
    meu = [l for l in enviados if l["mensagem"] == "teste de envio para a aplogs"]
    assert meu and meu[0]["nivel"] == "WARNING" and meu[0]["modulo"] == "rpa_proc" and "seq" not in meu[0]
    assert 0 < aplogs._estado["ultimo_log"] <= logs.ultimo_seq()   # o log "conectado" nasce no envio e vai no próximo ciclo
    RECEBIDO.clear()
    asyncio.run(aplogs.ciclo_rapido())
    assert not [l for lote in _por_rota("logs") for l in lote["logs"] if l["mensagem"] == "teste de envio para a aplogs"]


def test_job_rpa(fake_aplogs):
    e = {"id": "20261110-030000-abcd", "origem": "agendada", "modo": "simulacao", "status": "rodando",
         "inicio": "2026-11-10T06:00:00+00:00", "fim": None, "motivo": None,
         "certificados": [{"nome": "A", "status": "concluido"}, {"nome": "B", "status": "rodando"},
                          {"nome": "C", "status": "na fila"}, {"nome": "D", "status": "pulado: sessão inativa"}],
         "atual": {"certificado": "B", "fase": "Ativa"},
         "contagem": {"processados": 10, "pulados_cache": 2, "erros": 1, "inseriria": 3, "atualizaria": 1}}
    j = aplogs._job_rpa(e)
    assert j["id"] == "rpa_proc:20261110-030000-abcd" and j["status"] == "rodando"
    assert j["progresso"] == 50.0 and j["etapa"] == "B · Ativa" and "10 processado(s)" in j["mensagem"]
    assert aplogs._job_rpa({**e, "status": "concluida"})["status"] == "ok"
    assert aplogs._job_rpa({**e, "status": "interrompida"})["status"] == "interrompido"


def test_sem_conexao_nao_quebra(monkeypatch):
    monkeypatch.setattr(config, "APLOGS_URL", "http://127.0.0.1:9")    # porta fechada
    monkeypatch.setattr(config, "APLOGS_KEY", "x")
    aplogs._estado["conectado"] = None
    asyncio.run(aplogs.ciclo_completo())
    asyncio.run(aplogs.ciclo_rapido())
    assert aplogs._estado["conectado"] is False and aplogs.situacao()["ultimo_erro"]
