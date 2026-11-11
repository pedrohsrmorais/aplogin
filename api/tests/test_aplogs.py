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


# ── Rotina do RPA Proc na aplogs ─────────────────────────────────────────────

@pytest.fixture()
def rotina(monkeypatch):
    """Configuração do RPA em memória (não mexe no config.json de outros testes)."""
    from app.rpa_proc import agendador, registro
    registro.carregar()
    original = dict(agendador.config())
    monkeypatch.setattr(agendador, "_arquivo", lambda: registro.pasta() / "config_teste_aplogs.json")
    yield agendador
    agendador._cfg = original
    agendador._ultimo_tick = None


def test_heartbeat_leva_a_rotina(fake_aplogs, rotina):
    rotina._cfg = {**rotina.config(), "ligado": True, "modo": "simulacao", "janela_inicio": "14:00",
                   "janela_fim": "17:00", "intervalo_min": 60, "certificados": [2, 3]}
    hb = aplogs.montar_heartbeat()
    rpa = hb["dados"]["rpa_proc"]
    assert rpa["ligado"] is True and rpa["modo"] == "simulacao" and rpa["janela"] == "14:00–17:00"
    assert rpa["rotina"]["intervalo_min"] == 60 and len(rpa["rotina"]["certificados"]) == 2
    assert list(hb["dados"])[0] == "rpa_proc"            # o card da aplogs mostra a rotina primeiro
    assert "RPA ligado · SIMULACAO · janela 14:00–17:00" in hb["mensagem"]
    rotina._cfg = {**rotina._cfg, "ligado": False}
    assert "RPA desligado" in aplogs.montar_heartbeat()["mensagem"]


def test_heartbeat_tem_ip_da_vps_e_repositorio(monkeypatch):
    monkeypatch.setattr(config, "APLOGS_IP", "")
    monkeypatch.setattr(config, "APLOGS_REPOSITORIO", "Grupo-Studio/aplogin")
    monkeypatch.setattr(config, "GIT_BRANCH", "portal-receita")
    monkeypatch.setattr(config, "GIT_COMMIT", "7180595f50013c70d80d547366dc03ce82333946")
    aplogs._estado["ip_visto"] = None
    aplogs.anotar_host("localhost:3068")                  # nome não conta
    aplogs.anotar_host("192.168.1.100:3068")              # o app/web chamou a API pelo IP da VPS
    hb = aplogs.montar_heartbeat()
    assert hb["host"] == hb["ip"] == "192.168.1.100"
    assert hb["repositorio"] == "Grupo-Studio/aplogin" and hb["branch"] == "portal-receita"
    assert hb["commit"].startswith("7180595")
    assert hb["chave"]["ip"] == "192.168.1.100" and hb["chave"]["repositorio"] == "Grupo-Studio/aplogin"
    assert hb["chave"]["ip_origem"] == "host da requisição"
    assert hb["dados"]["chave"] == {"ip": "192.168.1.100", "repositorio": "Grupo-Studio/aplogin",
                                    "branch": "portal-receita", "commit": "7180595f5001"}
    monkeypatch.setattr(config, "APLOGS_IP", "192.168.1.150")   # o .env manda
    assert aplogs.montar_heartbeat()["chave"]["ip"] == "192.168.1.150"
    aplogs._estado["ip_visto"] = None


def test_saude_da_rotina(rotina):
    from datetime import datetime, timedelta
    from app.rpa_proc import registro
    store.preparar_diretorios()
    store.gravar(1, {"id": 1, "status": "active", "cookies": [{"name": "x"}]})
    store.gravar(2, {"id": 2, "status": "inactive"})
    rotina._cfg = {**rotina.config(), "ligado": False}
    assert rotina.saude() == []                                   # desligado: nada a vigiar

    rotina._cfg = {**rotina._cfg, "ligado": True, "janela_inicio": "00:00", "janela_fim": "00:00",
                   "intervalo_min": 30, "certificados": [1, 2]}
    rotina._ultimo_tick = None
    chaves = {p["chave"]: p for p in rotina.saude()}
    assert chaves["rpa_proc:agendador"]["severidade"] == "critico"
    assert chaves["rpa_proc:sem_sessao"]["dados"]["certificados"] == [certificados.obter(2)["nome"]]

    agora = datetime.now()
    rotina._ultimo_tick = agora
    fim_antigo = (agora - timedelta(hours=3)).astimezone().isoformat()
    exec_id = "20000101-000000-test"
    registro.nova_execucao({"id": exec_id, "origem": "agendada", "status": "concluida", "inicio": fim_antigo,
                            "fim": fim_antigo, "contagem": {}})
    try:
        chaves = {p["chave"] for p in rotina.saude(agora)}
        assert "rpa_proc:atrasada" in chaves and "rpa_proc:agendador" not in chaves
    finally:
        registro._execucoes.pop(exec_id, None)


def test_mudanca_de_config_vai_para_os_logs(fake_aplogs, rotina):
    aplogs._estado["forcar_completo"] = False
    rotina.atualizar_config({"intervalo_min": rotina.config()["intervalo_min"] + 7}, usuario="Pedro (web)")
    asyncio.run(aplogs.ciclo_rapido())
    enviados = [l for lote in _por_rota("logs") for l in lote["logs"]]
    assert any("Configuração alterada por Pedro (web)" in l["mensagem"] and l["modulo"] == "rpa_proc"
               for l in enviados)
    aplogs.avisar_mudanca()
    assert aplogs._estado["forcar_completo"] is True
