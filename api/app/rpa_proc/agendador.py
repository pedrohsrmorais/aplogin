"""
agendador.py
============
Liga/desliga, configuração e agenda do RPA Proc (DATA_DIR/rpa_proc/config.json).

Com o RPA ligado, dentro da janela de horário (padrão 00:00–08:00, como o RPA antigo),
uma execução começa sempre que a anterior terminou há pelo menos `intervalo_min` minutos.
Fora da janela, uma execução agendada para entre um certificado e outro.
"Executar agora" roda uma vez, na hora, ignorando a janela e o liga/desliga.
Só UMA execução por vez.
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timedelta

from .. import certificados
from . import banco as banco_mod
from . import pdf, registro
from .executor import FASES, Execucao

logger = logging.getLogger("rpa_proc")

PADRAO = {
    "ligado":             False,
    "modo":               "simulacao",       # simulacao | producao
    "validar_em_analise": False,             # só vale em produção
    "janela_inicio":      "00:00",
    "janela_fim":         "08:00",
    "intervalo_min":      60,
    "certificados":       [],                # vazio = todos
    "fases":              FASES,
    "proteger_servicos":  True,              # extração incompleta não apaga serviços já gravados
    "apenas_novos":       False,             # "Apenas insert em CNPJs novos": CNPJ que já existe no banco
                                             # (mesmo certificado) não é tocado
    "origem":             os.getenv("RPA_PROC_ORIGEM", "APLOGIN"),   # coluna origem do banco
}

_cfg: dict | None = None
_atual: Execucao | None = None
_tarefa_loop: asyncio.Task | None = None
_tarefa_exec: asyncio.Task | None = None
_ultimo_tick: datetime | None = None          # última volta do laço do agendador (vigia da aplogs)

TOLERANCIA_ATRASO_MIN = 10                    # rotina ligada e janela aberta, mas sem começar há esse tempo além do intervalo


def _arquivo():
    return registro.pasta() / "config.json"


def config() -> dict:
    global _cfg
    if _cfg is None:
        try:
            _cfg = {**PADRAO, **json.loads(_arquivo().read_text(encoding="utf-8"))}
        except (FileNotFoundError, ValueError):
            _cfg = dict(PADRAO)
    return _cfg


def _hhmm(v: str) -> tuple[int, int]:
    h, m = str(v).split(":")
    h, m = int(h), int(m)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(v)
    return h, m


def atualizar_config(novos: dict, usuario: str | None = None) -> dict:
    cfg = {**config()}
    for k, v in novos.items():
        if k not in PADRAO or v is None:
            continue
        cfg[k] = v
    if cfg["modo"] not in ("simulacao", "producao"):
        raise ValueError("modo deve ser 'simulacao' ou 'producao'")
    _hhmm(cfg["janela_inicio"]), _hhmm(cfg["janela_fim"])
    cfg["intervalo_min"] = max(1, int(cfg["intervalo_min"]))
    cfg["fases"] = [f for f in FASES if f in cfg["fases"]] or FASES
    validos = {c["id"] for c in certificados.listar()}
    cfg["certificados"] = [int(c) for c in cfg["certificados"] if int(c) in validos]
    if cfg["modo"] == "producao" and banco_mod.conectar() is None:
        raise ValueError("produção exige o banco configurado no .env (DB_* ou NEXT_PUBLIC_SUPABASE_URL + "
                         "SUPABASE_SERVICE_ROLE_KEY)")
    mudou = {k: [config().get(k), cfg[k]] for k in cfg if config().get(k) != cfg[k]}
    global _cfg
    _cfg = cfg
    tmp = _arquivo().with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, _arquivo())
    if mudou:
        registro.evento(f"Configuração alterada{f' por {usuario}' if usuario else ''}: "
                        + "; ".join(f"{k}: {a} → {b}" for k, (a, b) in mudou.items()),
                        tipo="config", nivel="aviso" if "modo" in mudou or "validar_em_analise" in mudou else "info",
                        dados={"usuario": usuario, "mudou": mudou})
    return cfg


def janela_aberta(agora: datetime | None = None) -> bool:
    agora = agora or datetime.now()
    cfg = config()
    ini, fim = _hhmm(cfg["janela_inicio"]), _hhmm(cfg["janela_fim"])
    t = (agora.hour, agora.minute)
    if ini == fim:
        return True                       # 24h
    return ini <= t < fim if ini < fim else (t >= ini or t < fim)


def _ultimo_fim() -> datetime | None:
    for e in registro.execucoes(50):
        if e.get("origem") == "agendada" and e.get("fim"):
            return datetime.fromisoformat(e["fim"]).astimezone().replace(tzinfo=None)
    return None


def proxima_execucao(agora: datetime | None = None) -> str | None:
    """Estimativa da próxima execução agendada (None = desligado)."""
    cfg = config()
    if not cfg["ligado"]:
        return None
    agora = agora or datetime.now()
    candidato = agora
    fim = _ultimo_fim()
    if fim:
        candidato = max(candidato, fim + timedelta(minutes=cfg["intervalo_min"]))
    for _ in range(24 * 60):
        if janela_aberta(candidato):
            return candidato.replace(second=0, microsecond=0).isoformat()
        candidato += timedelta(minutes=1)
    return None


def rodando() -> Execucao | None:
    return _atual if _atual and _atual.info["status"] == "rodando" else None


def iniciar_execucao(origem: str, certificados_ids=None, fases=None, reprocessar=False) -> dict:
    global _atual, _tarefa_exec
    if rodando():
        raise RuntimeError(f"já há uma execução rodando ({_atual.id})")
    _atual = Execucao(config(), origem, certificados_ids, fases, reprocessar,
                      janela_aberta if origem == "agendada" else None)
    _tarefa_exec = asyncio.create_task(_atual.rodar())
    return _atual.info


def parar(usuario: str | None = None) -> bool:
    ex = rodando()
    if not ex:
        return False
    ex.parar_pedido.set()
    msg = f"Parada pedida{f' por {usuario}' if usuario else ''} para a execução {ex.id} (para no próximo item)."
    logger.warning(f"[{ex.id}] {msg}")
    registro.evento(msg, nivel="aviso", tipo="execucao", execucao=ex.id)
    return True


async def _loop():
    global _ultimo_tick
    while True:
        _ultimo_tick = datetime.now()
        try:
            cfg = config()
            if cfg["ligado"] and not rodando() and janela_aberta():
                fim = _ultimo_fim()
                if not fim or datetime.now() - fim >= timedelta(minutes=cfg["intervalo_min"]):
                    iniciar_execucao("agendada")
        except Exception:
            logger.exception("[rpa_proc] falha no agendador")
        await asyncio.sleep(20)


def iniciar():
    global _tarefa_loop
    registro.carregar()
    config()
    _tarefa_loop = asyncio.create_task(_loop())
    logger.info(f"[rpa_proc] agendador pronto | ligado={config()['ligado']} | modo={config()['modo']}")


async def encerrar():
    if _tarefa_loop:
        _tarefa_loop.cancel()
    if rodando():
        _atual.parar_pedido.set()
        try:
            await asyncio.wait_for(asyncio.shield(_tarefa_exec), 20)
        except Exception:
            pass


def _certificados_da_rotina() -> list[dict]:
    escolhidos = set(config()["certificados"])
    return [c for c in certificados.listar() if not escolhidos or c["id"] in escolhidos]


def saude(agora: datetime | None = None) -> list[dict]:
    """Problemas da ROTINA agendada (vão para a aplogs). Só com o RPA ligado; vazio = tudo certo."""
    from .. import store
    cfg = config()
    if not cfg["ligado"]:
        return []
    agora = agora or datetime.now()
    problemas = []
    if _ultimo_tick is None or agora - _ultimo_tick > timedelta(minutes=2):
        problemas.append({
            "chave": "rpa_proc:agendador", "severidade": "critico",
            "titulo": "RPA Proc ligado, mas o agendador está parado",
            "descricao": "O laço que dispara as execuções agendadas não roda há mais de 2 minutos"
                         + (f" (última volta {_ultimo_tick:%d/%m %H:%M})" if _ultimo_tick else " (não iniciou)")
                         + ". Reinicie o container (docker compose restart receita-api) e veja os logs do módulo rpa_proc.",
        })
    elif janela_aberta(agora) and not rodando():
        fim = _ultimo_fim()
        limite = timedelta(minutes=cfg["intervalo_min"] + TOLERANCIA_ATRASO_MIN)
        inicio_janela = agora.replace(hour=_hhmm(cfg["janela_inicio"])[0], minute=_hhmm(cfg["janela_inicio"])[1],
                                      second=0, microsecond=0)
        if inicio_janela > agora:                 # janela que atravessa a meia-noite (ex.: 22:00–06:00)
            inicio_janela -= timedelta(days=1)
        if fim and agora - fim > limite and agora - inicio_janela > timedelta(minutes=TOLERANCIA_ATRASO_MIN):
            problemas.append({
                "chave": "rpa_proc:atrasada", "severidade": "erro",
                "titulo": "RPA Proc: a execução agendada não começou",
                "descricao": f"Janela {cfg['janela_inicio']}–{cfg['janela_fim']} aberta, intervalo de "
                             f"{cfg['intervalo_min']} min, e a última execução agendada terminou em {fim:%d/%m %H:%M}. "
                             "Veja os logs do módulo rpa_proc.",
            })
    sem_sessao = [c["nome"] for c in _certificados_da_rotina() if store.ler(c["id"]).get("status") != "active"]
    if sem_sessao:
        problemas.append({
            "chave": "rpa_proc:sem_sessao", "severidade": "aviso",
            "titulo": f"RPA Proc vai pular {len(sem_sessao)} certificado(s) sem sessão ativa",
            "descricao": ", ".join(sem_sessao) + " — faça o login no app desktop (aba Sessões) para entrarem na rotina.",
            "dados": {"certificados": sem_sessao},
        })
    return problemas


def resumo_rotina() -> dict:
    """A rotina como está configurada, para a aplogs (heartbeat)."""
    cfg = config()
    escolhidos = set(cfg["certificados"])
    return {
        "ligado": cfg["ligado"], "modo": cfg["modo"],
        "janela": f"{cfg['janela_inicio']}–{cfg['janela_fim']}" if cfg["janela_inicio"] != cfg["janela_fim"] else "dia todo",
        "janela_aberta": janela_aberta(), "intervalo_min": cfg["intervalo_min"],
        "validar_em_analise": cfg["validar_em_analise"] and cfg["modo"] == "producao",
        "fases": cfg["fases"],
        "certificados": "todos" if not escolhidos else [c["nome"] for c in _certificados_da_rotina()],
        "proteger_servicos": cfg["proteger_servicos"], "apenas_novos": cfg.get("apenas_novos", False),
        "origem": cfg["origem"],
        "proxima_execucao": proxima_execucao(),
    }


def status() -> dict:
    ex = rodando()
    b = banco_mod.conectar()
    return {
        "config":           config(),
        "rodando":          ex.info if ex else None,
        "janela_aberta":    janela_aberta(),
        "proxima_execucao": proxima_execucao(),
        "ultima_execucao":  next(iter(registro.execucoes(1)), None),
        "banco":            b.tipo if b else None,
        "ocr":              pdf.versao_ocr() is not None,
        "ocr_versao":       pdf.versao_ocr(),
        "fases":            FASES,
        "certificados":     [{"id": c["id"], "nome": c["nome"]} for c in certificados.listar()],
        "ultimo_evento":    registro.ultimo_seq(),
    }
