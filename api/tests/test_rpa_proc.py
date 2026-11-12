"""
test_rpa_proc.py
================
RPA Proc contra a réplica do portal de procurações (mock_procuracoes.py), com banco em memória.
"""

import json
import socket
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import pytest

AQUI = Path(__file__).parent
sys.path.insert(0, str(AQUI.parent))

from fastapi.testclient import TestClient  # noqa: E402

from app import store  # noqa: E402
from app.main import app  # noqa: E402
from app.rpa_proc import agendador, regras  # noqa: E402
from app.rpa_proc.banco import BancoMemoria  # noqa: E402

H = {"x-api-secret": "teste"}
MOCK = "http://127.0.0.1:8766"
SESSAO = "Studio Varejo"          # certificado 3 do aplogin (id_banco 8)


def _mock(caminho, metodo="GET"):
    req = urllib.request.Request(MOCK + caminho, method=metodo, data=b"" if metodo == "POST" else None)
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.loads(r.read() or b"{}")


def _linha_banco(cnpj, validade, **campos):
    base = {"cnpj": cnpj, "certificado_sessao": SESSAO, "validade": validade, "certificados_id": 8,
            "dados_cancelamento": None, "servicos_faltantes": [], "atualizado_em": "2026-01-01", "origem": "RPA"}
    return {**base, **campos}


@pytest.fixture(scope="module")
def client():
    mock = subprocess.Popen([sys.executable, str(AQUI / "mock_procuracoes.py"), "8766"])
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", 8766), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    try:
        with TestClient(app) as c:
            store.preparar_diretorios()
            store.gravar(3, {
                "id": 3, "status": "active", "logged_in_at": "2026-11-09T10:00:00+00:00",
                "cookies": [{"name": "sessao", "value": "valida", "domain": "127.0.0.1", "path": "/",
                             "expires": -1, "httpOnly": True, "secure": False, "sameSite": "Lax"}],
                # espelho do aplogin (só parte dos itens: a página é a fonte da verdade)
                "recebidas": [
                    {"nome": "CARVALHO INDUSTRIA LTDA", "documento": "22.222.222/0001-22",
                     "documento_digitos": "22222222000122", "validade": "30/11/2026", "situacao": "Ativa"},
                    {"nome": "ALFA COMERCIO LTDA", "documento": "11.111.111/0001-11",
                     "documento_digitos": "11111111000111", "validade": "31/12/2027", "situacao": "Em Análise"},
                ],
            })
            BancoMemoria.linhas.clear()
            BancoMemoria.linhas[("22222222000122", SESSAO, "30/11/2026")] = _linha_banco(
                "22222222000122", "30/11/2026", nome_empresa="CARVALHO INDUSTRIA LTDA", status_procuracao="Ativa",
                todos_servicos=True, servicos=["TODOS"], data_procuracao="2026-07-08")
            BancoMemoria.linhas[("33333333000133", SESSAO, "01/09/2030")] = _linha_banco(
                "33333333000133", "01/09/2030", nome_empresa="DELTA SERVICOS LTDA", status_procuracao="Ativa",
                todos_servicos=True, servicos=["TODOS"], data_procuracao="2026-03-15")
            BancoMemoria.linhas[("55555555000155", SESSAO, "04/12/2030")] = _linha_banco(
                "55555555000155", "04/12/2030", nome_empresa="FOXTROT LTDA", status_procuracao="Ativa",
                todos_servicos=True, servicos=["TODOS"], data_procuracao="2025-12-04")
            yield c
    finally:
        mock.terminate()


def _executar(client, **pedido):
    r = client.post("/api/rpa-proc/executar", headers=H, json={"certificados": [3], **pedido})
    assert r.status_code == 202, r.text
    exec_id = r.json()["execucao"]["id"]
    for _ in range(480):
        st = client.get("/api/rpa-proc/status", headers=H).json()
        if not st["rodando"]:
            break
        time.sleep(0.25)
    e = client.get(f"/api/rpa-proc/execucoes/{exec_id}", headers=H).json()["execucao"]
    ev = client.get("/api/rpa-proc/eventos", headers=H, params={"execucao": exec_id, "limite": 5000}).json()["eventos"]
    res = client.get(f"/api/rpa-proc/execucoes/{exec_id}/resultados", headers=H).json()["resultados"]
    return e, ev, res


# ── Regras portadas (paridade com o rpa_proc_eletronica) ──────────────────────

def test_regras_todos_os_servicos_e_parcial():
    assert regras.auditar_servicos([], regras.TEXTO_TODOS_SERVICOS, regras.SERVICOS_MESTRE) == \
        ("Todos os serviços", "Nenhum")
    situacao, faltantes = regras.auditar_servicos(["Processos Digitais", "Cópia de Declaração"], "x" * 300,
                                                  regras.SERVICOS_MESTRE)
    assert situacao == "Processos Digitais\nCópia de Declaração" and "Processos Digitais" not in faltantes
    assert regras.auditar_servicos([], "curto", regras.SERVICOS_MESTRE) == ("Extração incompleta", "Indisponível")


def test_regras_datas_e_cancelamento():
    texto = ("Serviços ...\nPORTO ALEGRE, 8 de Julho de 2026.\n"
             "Assinado conforme Medida Provisória nº 2.200-2, de 24 de agosto de 2001.")
    assert regras._extrair_data_rodape(texto).isoformat() == "2026-07-08"          # ignora a data da MP
    assert regras._extrair_inicio_vigencia("Vigência 08/07/2026 a 30/10/2026").isoformat() == "2026-07-08"
    assert regras._extrair_secao_cancelamento("Dados do Cancelamento\nPelo outorgante\nFechar") == "Pelo outorgante"


def test_regras_linha_do_banco():
    reg = {"Status_Procuracao": "Ativa", "De_Quem": "X LTDA", "CNPJ_CPF_Origem": "22.222.222/0001-22",
           "Validade": "30/11/2026", "Situacao_Servicos": "Todos os serviços", "Servicos_Faltantes": "Nenhum",
           "Dados_Cancelamento": "N/A", "Data_Procuracao": ""}
    linha = regras.montar_linha(reg, SESSAO, 8, "agora", "APLOGIN")
    assert linha["cnpj"] == "22222222000122" and linha["servicos"] == ["TODOS"] and linha["todos_servicos"]
    assert linha["dados_cancelamento"] is None and linha["data_procuracao"] is None and linha["servicos_faltantes"] == []
    reg["Situacao_Servicos"] = "Extração incompleta"
    assert regras.montar_linha(reg, SESSAO, 8, "agora", "APLOGIN")["servicos"] == []


def test_regras_servicos_pelo_cod_e_consolidacao():
    texto = ("Serviços Autorizados\n \nPGDAS-D - a partir de 01/2018 Cód.00146\n \nCHAT RFB e Receita Atende - Todos "
             "os serviços disponíveis para atendimento Cód.00197\nPELOTAS, 12 de Novembro de 2026.\nConsulte a página "
             "de autenticação no final deste documento.")
    assert regras.servicos_do_pdf(texto) == ["PGDAS-D - a partir de 01/2018",
                                             "CHAT RFB e Receita Atende - Todos os serviços disponíveis para atendimento"]
    situacao, faltantes = regras.auditar_pdf(texto)
    assert situacao.startswith("PGDAS-D") and "CHATRFB" not in faltantes          # apelido do CHAT RFB
    assert regras.servicos_do_pdf("Serviços Autorizados\nTodos os serviços") == []
    a = {"cnpj": "1", "validade": "30/04/2027", "todos_servicos": False, "servicos": ["X", "Y"],
         "data_procuracao": "2026-05-14", "nome_empresa": "A"}
    b = {"cnpj": "1", "validade": "01/05/2027", "todos_servicos": False, "servicos": ["Y", "PGDAS-D"],
         "data_procuracao": "2026-11-12", "nome_empresa": "B"}
    linha, idx = regras.consolidar_ativas([a, b], ["JORGE", "JORGE ZANETTI"], SESSAO, 8, "agora", "APLOGIN")
    assert idx == 1 and linha["validade"] == "01/05/2027" and linha["servicos"] == ["X", "Y", "PGDAS-D"]
    assert linha["data_procuracao"] == "2026-11-12" and linha["status_procuracao"] == "Ativa"
    assert linha["nome_empresa"] == "JORGE ZANETTI" and linha["dados_cancelamento"] is None
    todos, _ = regras.consolidar_ativas([a, {**b, "todos_servicos": True, "servicos": ["TODOS"]}], ["", ""],
                                        SESSAO, 8, "agora", "APLOGIN")
    assert todos["todos_servicos"] and todos["servicos"] == ["TODOS"] and todos["servicos_faltantes"] == []


def test_janela_de_horario(client):
    agendador.atualizar_config({"janela_inicio": "22:00", "janela_fim": "06:00"})
    assert agendador.janela_aberta(datetime(2026, 1, 1, 23, 30)) and agendador.janela_aberta(datetime(2026, 1, 1, 5, 0))
    assert not agendador.janela_aberta(datetime(2026, 1, 1, 12, 0))
    agendador.atualizar_config({"janela_inicio": "00:00", "janela_fim": "08:00"})


def test_config_valida(client):
    assert client.put("/api/rpa-proc/config", headers=H, json={"modo": "outro"}).status_code == 400
    assert client.put("/api/rpa-proc/config", headers=H, json={"janela_inicio": "25:00"}).status_code == 400
    st = client.get("/api/rpa-proc/status", headers=H).json()
    assert st["config"]["modo"] == "simulacao" and st["config"]["ligado"] is False and st["banco"] == "memoria"
    assert client.get("/api/rpa-proc/status").status_code == 401


# ── Execução: simulação ──────────────────────────────────────────────────────

EXECS = {}


def _linha_de(res, documento):
    """O resultado que vai para o banco (Expirada/Cancelada, ou a linha consolidada das Ativas)."""
    return next(r for r in res if r["documento"] == documento and r.get("linha"))


def test_simulacao_nao_grava_nem_valida_e_compara_com_o_banco(client):
    antes = {k: dict(v) for k, v in BancoMemoria.linhas.items()}
    e, ev, res = _executar(client)
    EXECS["simulacao"] = e["id"]
    assert e["status"] == "concluida", e
    k = e["contagem"]
    assert k["processados"] == 9 and k["gravados"] == 0 and k["validados"] == 0 and k["erros"] == 0, k
    assert (k["inseriria"], k["atualizaria"], k["igual"]) == (2, 0, 1), k
    assert (k["nao_existe"], k["consolidadas"], k["incompletas"]) == (2, 1, 1), k
    assert BancoMemoria.linhas == antes                                    # nada gravado
    log = _mock("/api/_log")
    assert log["validacoes"] == [] and log["representar"] == 0             # não validou, não clicou em Representar
    docs = {r["documento"] for r in res}
    assert "99.999.999/0001-99" not in docs                                # aba Concedidas ignorada

    # Em Análise: não grava
    alfa = next(r for r in res if r["documento"] == "11.111.111/0001-11")
    assert alfa["acao"] == "nao_grava" and alfa["linha"] is None and alfa["data_procuracao"] == "2026-07-08"
    # Expirada/Cancelada: só atualizam linha que já existe
    gama = _linha_de(res, "66.666.666/0001-66")
    assert gama["acao"] == "nao_existe" and gama["so_atualiza"] and gama["dados_cancelamento"].startswith("Expirada")
    assert _linha_de(res, "77.777.777/0001-77")["acao"] == "nao_existe"
    # Ativa: CARVALHO igual; EPSILON nova; FOXTROT (PDF sem texto) não grava
    carvalho = _linha_de(res, "22.222.222/0001-22")
    assert carvalho["acao"] == "igual" and carvalho["antes"]["nome_empresa"] == "CARVALHO INDUSTRIA LTDA"
    epsilon = _linha_de(res, "44.444.444/0001-44")
    assert epsilon["acao"] == "inserir" and epsilon["antes"] is None and epsilon["banco_lido"]
    assert any(r["documento"] == "44.444.444/0001-44" and r["metodo"] == "pdf/fitz" for r in res)   # PDF sem tela
    assert not any(r["documento"] == "55.555.555/0001-55" and r.get("linha") for r in res)
    # DELTA: duas Ativas → uma linha (validade mais longa, serviços das duas, data mais recente)
    delta = _linha_de(res, "33.333.333/0001-33")
    linha = delta["linha"]
    assert delta["fase"] == "Ativa (consolidada)" and len(delta["consolidado_de"]) == 2
    assert linha["validade"] == "01/09/2031" and linha["status_procuracao"] == "Ativa" and delta["acao"] == "inserir"
    assert linha["data_procuracao"] == "2026-11-10" and linha["todos_servicos"] is False
    assert {"PGDAS-D - a partir de 01/2018", "Acessar o sistema DCTFWeb", "Processos Digitais",
            "Situação Fiscal do Contribuinte"} <= set(linha["servicos"])
    assert len(linha["servicos"]) == len(set(linha["servicos"]))            # sem repetir
    assert "CHATRFB - Todos os serviços disponíveis no canal de atendimento" not in linha["servicos_faltantes"]
    assert "Acessar o sistema DCTFWeb" not in linha["servicos_faltantes"]

    msgs = " | ".join(x["mensagem"] for x in ev)
    assert "SIMULAÇÃO: validaria 11.111.111/0001-11" in msgs
    assert "123.456.789-09 é CPF — NÃO validado" in msgs
    assert "LINHA CONSOLIDADA de 2 Ativas" in msgs
    assert "CNPJ NÃO gravado nesta execução" in msgs                        # FOXTROT
    assert any(x["tipo"] == "plano" for x in ev)
    # conferência da paginação contra o contador do filtro (Ativa tem 5 itens em páginas de 3)
    assert "Studio Varejo [Ativa]: página 2." in msgs
    assert "Studio Varejo [Ativa]: 5 de 5 item(ns) percorridos." in msgs
    assert "Studio Varejo [Em Análise]: 2 de 2 item(ns) percorridos." in msgs
    assert "passaram pela paginação" not in msgs and "a paginação parou" not in msgs


# ── Simulação → banco: "Gravar selecionados" ─────────────────────────────────

def test_gravar_selecionados_da_simulacao_e_desfazer(client):
    exec_id = EXECS["simulacao"]
    res = client.get(f"/api/rpa-proc/execucoes/{exec_id}/resultados", headers=H).json()["resultados"]
    delta, novo, carvalho, gama = (_linha_de(res, d)["idx"] for d in (
        "33.333.333/0001-33", "44.444.444/0001-44", "22.222.222/0001-22", "66.666.666/0001-66"))
    so_lida = next(r["idx"] for r in res if r["documento"] == "33.333.333/0001-33" and r["acao"] == "lida")
    original = {k: dict(v) for k, v in BancoMemoria.linhas.items()}
    # Outro processo mudou a linha da CARVALHO depois da simulação
    BancoMemoria.linhas[("22222222000122", SESSAO, "30/11/2026")]["nome_empresa"] = "CARVALHO (MUDADO POR OUTRO)"
    url = f"/api/rpa-proc/execucoes/{exec_id}/gravar"

    previa = client.post(url, headers=H, json={"itens": [delta, novo, carvalho, gama, so_lida, 999]}).json()
    assert previa["confirmado"] is False and previa["diario"] is None
    por = {i["idx"]: i for i in previa["itens"]}
    assert por[delta]["resultado"] == "gravar" and por[delta]["acao"] == "inserir"
    assert por[novo]["resultado"] == "gravar" and por[novo]["acao"] == "inserir"
    assert por[carvalho]["resultado"] == "conflito" and "nome_empresa" in por[carvalho]["conflito"]
    assert por[gama]["resultado"] == "nao_existe"                          # Expirada não insere
    assert por[so_lida]["resultado"] == "sem_linha"                        # vai pela linha consolidada
    assert por[999]["resultado"] == "invalido"
    assert ("33333333000133", SESSAO, "01/09/2031") not in BancoMemoria.linhas   # prévia não grava

    r = client.post(url, headers=H, json={"itens": [delta, novo, carvalho], "confirmar": True, "usuario": "Pedro"}).json()
    assert r["contagem"] == {"gravado": 2, "conflito": 1}, r["contagem"]
    diario_id = r["diario"]
    assert diario_id.startswith("apl-")
    linhas = BancoMemoria.linhas
    nova_delta = linhas[("33333333000133", SESSAO, "01/09/2031")]
    assert "PGDAS-D - a partir de 01/2018" in nova_delta["servicos"] and nova_delta["origem"] == "APLOGIN"
    assert linhas[("33333333000133", SESSAO, "01/09/2030")] == original[("33333333000133", SESSAO, "01/09/2030")]
    assert any(k[0] == "44444444000144" for k in linhas)                                         # inserida
    assert linhas[("22222222000122", SESSAO, "30/11/2026")]["nome_empresa"] == "CARVALHO (MUDADO POR OUTRO)"

    # Não grava duas vezes; a tela mostra o que já foi gravado
    de_novo = client.post(url, headers=H, json={"itens": [delta], "confirmar": True}).json()
    assert de_novo["itens"][0]["resultado"] == "ja_gravado"
    res = client.get(f"/api/rpa-proc/execucoes/{exec_id}/resultados", headers=H).json()["resultados"]
    assert res[delta]["aplicado"]["por"] == "Pedro" and res[delta]["aplicado"]["diario"] == diario_id

    # Diário de desfazer
    d = client.get(f"/api/rpa-proc/desfazer/{diario_id}", headers=H).json()
    assert d["diario"]["tipo"] == "aplicacao" and d["diario"]["simulacao"] == exec_id and d["diario"]["por"] == "Pedro"
    assert d["diario"]["gravacoes"] == 2 and d["diario"]["inseridas"] == 2
    entradas = {e["documento"]: e for e in d["entradas"]}
    assert entradas["33.333.333/0001-33"]["antes"] is None and entradas["33.333.333/0001-33"]["acao"] == "inseriu"

    # Outro processo mexe na linha inserida: o desfazer não passa por cima dela
    chave_novo = next(k for k in linhas if k[0] == "44444444000144")
    linhas[chave_novo]["origem"] = "RPA"
    previa = client.post(f"/api/rpa-proc/desfazer/{diario_id}", headers=H, json={}).json()
    por = {i["documento"]: i["resultado"] for i in previa["itens"]}
    assert por == {"33.333.333/0001-33": "apagar", "44.444.444/0001-44": "conflito"}
    sql = client.get(f"/api/rpa-proc/desfazer/{diario_id}/sql", headers=H)
    assert sql.status_code == 200 and "BEGIN;" in sql.text and "COMMIT;" in sql.text
    assert "DELETE FROM cnpj_certificados WHERE cnpj = '44444444000144'" in sql.text
    assert "DELETE FROM cnpj_certificados WHERE cnpj = '33333333000133'" in sql.text
    assert "AND origem = 'APLOGIN'" in sql.text

    feito = client.post(f"/api/rpa-proc/desfazer/{diario_id}", headers=H, json={"confirmar": True}).json()
    assert feito["contagem"] == {"ok": 1, "conflito": 1}
    assert ("33333333000133", SESSAO, "01/09/2031") not in linhas
    assert chave_novo in linhas                                             # conflito: ficou
    assert client.get(f"/api/rpa-proc/desfazer/{diario_id}", headers=H).json()["diario"]["desfeitas"] == 1

    # Volta ao estado do começo do teste para os próximos
    linhas.pop(chave_novo)
    linhas[("22222222000122", SESSAO, "30/11/2026")]["nome_empresa"] = "CARVALHO INDUSTRIA LTDA"
    assert linhas == original


def test_gravar_so_de_simulacao(client):
    assert client.post("/api/rpa-proc/execucoes/nao-existe/gravar", headers=H, json={"itens": [0]}).status_code == 409
    assert client.post("/api/rpa-proc/desfazer/nao-existe", headers=H, json={}).status_code == 409
    assert client.get("/api/rpa-proc/desfazer/nao-existe/sql", headers=H).status_code == 404


def test_segunda_simulacao_usa_o_cache(client):
    e, _ev, res = _executar(client)
    k = e["contagem"]
    # tudo em dia, menos o PDF sem texto (extração incompleta é sempre re-tentada, como no RPA)
    assert k["pulados_cache"] == 8 and k["processados"] == 1, k
    # a linha consolidada da DELTA é montada de novo com o que ficou no cache (sem abrir os PDFs)
    assert _linha_de(res, "33.333.333/0001-33")["linha"]["validade"] == "01/09/2031"


def test_parar(client):
    r = client.post("/api/rpa-proc/executar", headers=H, json={"certificados": [3], "reprocessar": True})
    assert r.status_code == 202
    assert client.post("/api/rpa-proc/executar", headers=H, json={}).status_code == 409   # só uma por vez
    assert client.post("/api/rpa-proc/parar", headers=H).json()["parando"] is True
    for _ in range(200):
        if not client.get("/api/rpa-proc/status", headers=H).json()["rodando"]:
            break
        time.sleep(0.25)
    e = client.get(f"/api/rpa-proc/execucoes/{r.json()['execucao']['id']}", headers=H).json()["execucao"]
    assert e["status"] == "interrompida"


# ── Execução: produção ───────────────────────────────────────────────────────

def test_producao_grava_e_valida_so_cnpj(client):
    r = client.put("/api/rpa-proc/config", headers=H,
                   json={"modo": "producao", "validar_em_analise": True, "usuario": "teste"})
    assert r.status_code == 200
    EXECS["antes_producao"] = {k: dict(v) for k, v in BancoMemoria.linhas.items()}
    e, ev, res = _executar(client, reprocessar=True)
    EXECS["producao"] = e["id"]
    assert e["status"] == "concluida", e
    k = e["contagem"]
    assert k["validados"] == 1 and k["erros"] == 0, k
    # ALFA validada vira Ativa e entra na fase Ativa (linha nova); DELTA consolidada (linha nova);
    # EPSILON nova; CARVALHO igual (nada gravado); FOXTROT incompleta; GAMA/HOTEL não existem
    assert (k["gravados"], k["igual"], k["nao_existe"], k["incompletas"]) == (3, 1, 2, 1), k
    EXECS["gravados"] = k["gravados"]
    assert _mock("/api/_log")["validacoes"] == ["11.111.111/0001-11"]   # CPF nunca é validado
    linhas = BancoMemoria.linhas
    assert linhas[("11111111000111", SESSAO, "31/12/2027")]["status_procuracao"] == "Ativa"
    assert not any(k[0] == "12345678909" for k in linhas)                 # Em Análise não grava
    assert not any(k[0] in ("66666666000166", "77777777000177") for k in linhas)   # Expirada/Cancelada não inserem
    antiga = EXECS["antes_producao"][("33333333000133", SESSAO, "01/09/2030")]
    assert linhas[("33333333000133", SESSAO, "01/09/2030")] == antiga     # Ativa mais antiga: fica como está
    delta = linhas[("33333333000133", SESSAO, "01/09/2031")]
    assert delta["todos_servicos"] is False and "PGDAS-D - a partir de 01/2018" in delta["servicos"]
    assert delta["data_procuracao"] == "2026-11-10" and delta["origem"] == "APLOGIN"
    assert linhas[("55555555000155", SESSAO, "04/12/2030")]["servicos"] == ["TODOS"]   # incompleta: não mexe
    iguais = [r for r in res if r.get("sem_mudanca")]
    assert iguais and all(not r["gravado"] and not r["erro"] for r in iguais)
    for r in iguais:                                  # nada mudou na linha: nem atualizado_em nem origem
        chave = (r["linha"]["cnpj"], SESSAO, r["validade"])
        assert {c: linhas[chave][c] for c in ("atualizado_em", "origem")} == \
               {c: r["antes"][c] for c in ("atualizado_em", "origem")}
    assert any(x["nivel"] == "acao" and "VALIDADO no portal" in x["mensagem"] for x in ev)
    client.put("/api/rpa-proc/config", headers=H, json={"modo": "simulacao", "validar_em_analise": False})


def test_desfazer_execucao_de_producao(client):
    exec_id = EXECS["producao"]
    diarios = {d["id"]: d for d in client.get("/api/rpa-proc/desfazer", headers=H).json()["diarios"]}
    d = diarios[exec_id]
    assert d["tipo"] == "execucao" and d["gravacoes"] == EXECS["gravados"]
    previa = client.post(f"/api/rpa-proc/desfazer/{exec_id}", headers=H, json={}).json()
    assert set(previa["contagem"]) <= {"restaurar", "apagar"}, previa["contagem"]
    feito = client.post(f"/api/rpa-proc/desfazer/{exec_id}", headers=H, json={"confirmar": True, "usuario": "Pedro"}).json()
    assert set(feito["contagem"]) == {"ok"} and feito["contagem"]["ok"] == EXECS["gravados"], feito["contagem"]
    assert BancoMemoria.linhas == EXECS["antes_producao"]                 # banco exatamente como antes
    de_novo = client.post(f"/api/rpa-proc/desfazer/{exec_id}", headers=H, json={}).json()
    assert de_novo["itens"] == []                                        # nada mais a desfazer
    ev = client.get("/api/rpa-proc/eventos", headers=H, params={"limite": 5000}).json()["eventos"]
    assert any("Pedro" in x["mensagem"] and f"diário {exec_id}" in x["mensagem"] for x in ev)


def test_producao_nao_grava_sem_ler_o_antes(client, monkeypatch):
    def falha(*_a, **_k):
        raise RuntimeError("banco fora do ar")
    monkeypatch.setattr(BancoMemoria, "ler", falha)
    client.put("/api/rpa-proc/config", headers=H, json={"modo": "producao", "validar_em_analise": False})
    antes = {k: dict(v) for k, v in BancoMemoria.linhas.items()}
    try:
        e, ev, res = _executar(client, reprocessar=True, fases=["Cancelada"])
    finally:
        client.put("/api/rpa-proc/config", headers=H, json={"modo": "simulacao"})
    assert e["contagem"]["gravados"] == 0 and e["contagem"]["erros"] >= 1, e["contagem"]
    assert BancoMemoria.linhas == antes
    assert all(not r["gravado"] and "não deu para ler" in (r["erro"] or "") for r in res)


def test_desfazer_so_a_marcacao(client):
    """Gravação que só trocou atualizado_em/origem (versões antigas gravavam linha igual) volta sozinha,
    sem mexer nas gravações que mudaram dados."""
    from app.rpa_proc import diario
    chave_igual = ("22222222000122", SESSAO, "30/11/2026")
    chave_mudou = ("33333333000133", SESSAO, "01/09/2030")
    antes_igual, antes_mudou = dict(BancoMemoria.linhas[chave_igual]), dict(BancoMemoria.linhas[chave_mudou])
    did = "teste-marcacao"
    diario.abrir(did, "execucao", por="teste")
    for chave, novos in ((chave_igual, {}), (chave_mudou, {"nome_empresa": "MUDOU DE VERDADE"})):
        atual = dict(BancoMemoria.linhas[chave])
        nova = {**atual, **novos, "atualizado_em": "2026-11-11T20:00:00+00:00", "origem": "APLOGIN"}
        n = diario.antes(did, "upsert", chave, atual, nova, chave[0])
        BancoMemoria.linhas[chave] = nova
        diario.depois(did, n, True, dict(nova))
    assert client.get(f"/api/rpa-proc/desfazer/{did}", headers=H).json()["diario"]["sem_mudanca_pendentes"] == 1
    previa = client.post(f"/api/rpa-proc/desfazer/{did}", headers=H, json={"so_sem_mudanca": True}).json()
    assert [i["chave"]["cnpj"] for i in previa["itens"]] == ["22222222000122"]
    feito = client.post(f"/api/rpa-proc/desfazer/{did}", headers=H, json={"so_sem_mudanca": True, "confirmar": True}).json()
    assert feito["contagem"] == {"ok": 1}
    assert BancoMemoria.linhas[chave_igual] == antes_igual                         # origem volta a RPA
    assert BancoMemoria.linhas[chave_mudou]["nome_empresa"] == "MUDOU DE VERDADE"   # mudança real fica
    sql = client.get(f"/api/rpa-proc/desfazer/{did}/sql", headers=H, params={"so_sem_mudanca": True}).text
    assert "33333333000133" not in sql
    BancoMemoria.linhas[chave_mudou] = antes_mudou


def test_apenas_insert_em_cnpjs_novos(client):
    """Com "Apenas insert em CNPJs novos", CNPJ que já tem linha no banco (neste certificado) não é tocado."""
    antes = {k: dict(v) for k, v in BancoMemoria.linhas.items()}
    assert client.put("/api/rpa-proc/config", headers=H, json={"apenas_novos": True}).json()["config"]["apenas_novos"]
    try:
        e, ev, res = _executar(client, reprocessar=True, fases=["Ativa"])
    finally:
        client.put("/api/rpa-proc/config", headers=H, json={"apenas_novos": False})
    assert e["apenas_novos"] is True and e["status"] == "concluida", e
    k = e["contagem"]
    assert k["cnpj_ja_existe"] == 2 and k["inseriria"] == 2, k     # CARVALHO e DELTA já existem
    assert _linha_de(res, "22.222.222/0001-22")["acao"] == "cnpj_ja_existe"
    # DELTA: a linha consolidada teria validade nova (2031), mas o CNPJ já existe → nada
    assert _linha_de(res, "33.333.333/0001-33")["acao"] == "cnpj_ja_existe"
    assert _linha_de(res, "44.444.444/0001-44")["acao"] == "inserir"   # CNPJ novo
    assert BancoMemoria.linhas == antes                                # simulação: nada gravado
    assert any("APENAS INSERT EM CNPJs NOVOS" in x["mensagem"] for x in ev)
