"""
rotas.py
========
Rotas do RPA Proc (/api/rpa-proc/...). Todas exigem o x-api-secret.

  GET    /api/rpa-proc/status                    liga/desliga, config, execução atual, próxima, banco, OCR
  PUT    /api/rpa-proc/config                    altera a configuração (ligado, modo, janela, ...)
  POST   /api/rpa-proc/executar                  executa agora (certificados/fases/reprocessar opcionais)
  POST   /api/rpa-proc/parar                     para a execução atual no próximo item
  GET    /api/rpa-proc/execucoes                 histórico de execuções
  GET    /api/rpa-proc/execucoes/{id}            uma execução
  GET    /api/rpa-proc/execucoes/{id}/resultados cada procuração processada (dados + ação no banco)
  POST   /api/rpa-proc/execucoes/{id}/gravar     SIMULAÇÃO → banco: grava os itens escolhidos
                                                 (confirmar=false = só a prévia)
  GET    /api/rpa-proc/desfazer                  diários de desfazer (execuções em produção e gravações à mão)
  GET    /api/rpa-proc/desfazer/{id}             as gravações de um diário (antes / depois / desfeita)
  POST   /api/rpa-proc/desfazer/{id}             desfaz (todas ou só "itens"; confirmar=false = só a prévia)
  GET    /api/rpa-proc/desfazer/{id}/sql         script SQL de desfazer (para rodar no Supabase sem o aplogin)
  GET    /api/rpa-proc/eventos?desde=&execucao=&nivel=   linha do tempo (para acompanhar ao vivo)
  GET    /api/rpa-proc/anexos/{exec}/{arquivo}   print/HTML do navegador no momento de um erro
  DELETE /api/rpa-proc/cache?modo=simulacao      esquece o que já foi processado (re-processa tudo)
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel

from .. import aplogs
from . import agendador, aplicar, depuracao, diario, registro

router = APIRouter(prefix="/api/rpa-proc", tags=["rpa_proc"])


class Config(BaseModel):
    ligado: bool | None = None
    modo: str | None = None
    validar_em_analise: bool | None = None
    janela_inicio: str | None = None
    janela_fim: str | None = None
    intervalo_min: int | None = None
    certificados: list[int] | None = None
    fases: list[str] | None = None
    proteger_servicos: bool | None = None
    apenas_novos: bool | None = None
    origem: str | None = None
    usuario: str | None = None      # quem mudou (aparece nos eventos)


class PedidoExecucao(BaseModel):
    certificados: list[int] | None = None
    fases: list[str] | None = None
    reprocessar: bool = False
    usuario: str | None = None


def _quem(request: Request, informado: str | None) -> str | None:
    """Na web, o nome vem da sessão (cookie assinado), não do corpo do pedido."""
    nome = getattr(request.state, "usuario_web", None)
    return f"{nome} (web)" if nome else informado


@router.get("/status")
async def status():
    return {"ok": True, **agendador.status(), "aplogs": aplogs.situacao()}


@router.put("/config")
async def configurar(cfg: Config, request: Request):
    dados: dict[str, Any] = cfg.model_dump(exclude_none=True)
    usuario = _quem(request, dados.pop("usuario", None))
    try:
        novo = agendador.atualizar_config(dados, usuario)
    except ValueError as e:
        raise HTTPException(400, str(e))
    aplogs.avisar_mudanca()          # a aplogs recebe a rotina nova no próximo ciclo (≤ 5 s)
    return {"ok": True, "config": novo}


@router.post("/executar", status_code=202)
async def executar(p: PedidoExecucao, request: Request):
    usuario = _quem(request, p.usuario)
    try:
        info = agendador.iniciar_execucao("manual" + (f" ({usuario})" if usuario else ""),
                                          p.certificados, p.fases, p.reprocessar)
    except RuntimeError as e:
        raise HTTPException(409, str(e))
    return {"ok": True, "execucao": info}


@router.post("/parar")
async def parar(request: Request, usuario: str | None = None):
    return {"ok": True, "parando": agendador.parar(_quem(request, usuario))}


@router.get("/execucoes")
async def execucoes(limite: int = 100):
    return {"ok": True, "execucoes": registro.execucoes(limite)}


@router.get("/execucoes/{exec_id}")
async def execucao(exec_id: str):
    e = registro.execucao(exec_id)
    if not e:
        raise HTTPException(404, "execução não encontrada")
    return {"ok": True, "execucao": e}


@router.get("/execucoes/{exec_id}/resultados")
async def resultados(exec_id: str):
    """Cada procuração processada. "idx" é o número do item (usado no gravar) e "aplicado" diz se um
    item da simulação já foi gravado à mão."""
    aplicados = registro.aplicados(exec_id)
    lista = [{**r, "idx": i, "aplicado": aplicados.get(str(i))} for i, r in enumerate(registro.resultados(exec_id))]
    return {"ok": True, "resultados": lista}


class PedidoGravar(BaseModel):
    itens: list[int]                 # "idx" dos resultados
    confirmar: bool = False          # False = só a prévia (nada é gravado)
    forcar: bool = False             # grava mesmo se a linha mudou no banco depois da simulação
    usuario: str | None = None


@router.post("/execucoes/{exec_id}/gravar")
async def gravar(exec_id: str, p: PedidoGravar, request: Request):
    try:
        r = await aplicar.gravar_selecionados(exec_id, p.itens, p.confirmar, p.forcar, _quem(request, p.usuario))
    except aplicar.Recusado as e:
        raise HTTPException(409, str(e))
    return {"ok": True, **r}


@router.get("/desfazer")
async def diarios(limite: int = 200):
    return {"ok": True, "diarios": diario.listar(limite)}


@router.get("/desfazer/{diario_id}")
async def um_diario(diario_id: str):
    info = diario.obter(diario_id)
    if not info:
        raise HTTPException(404, "diário de desfazer não encontrado")
    return {"ok": True, "diario": info, "entradas": diario.entradas(diario_id)}


class PedidoDesfazer(BaseModel):
    itens: list[int] | None = None   # números das gravações ("n"); vazio = todas
    confirmar: bool = False          # False = só a prévia (nada muda no banco)
    so_sem_mudanca: bool = False     # só as gravações que não mudaram dado nenhum (só atualizado_em/origem)
    usuario: str | None = None


@router.post("/desfazer/{diario_id}")
async def desfazer(diario_id: str, p: PedidoDesfazer, request: Request):
    try:
        r = await aplicar.desfazer(diario_id, p.itens, p.confirmar, _quem(request, p.usuario), p.so_sem_mudanca)
    except aplicar.Recusado as e:
        raise HTTPException(409, str(e))
    return {"ok": True, **r}


@router.get("/desfazer/{diario_id}/sql")
async def desfazer_sql(diario_id: str, so_sem_mudanca: bool = False):
    if not diario.obter(diario_id):
        raise HTTPException(404, "diário de desfazer não encontrado")
    return PlainTextResponse(diario.sql(diario_id, so_sem_mudanca), headers={
        "Content-Disposition": f'attachment; filename="desfazer_{diario_id}.sql"'})


@router.get("/eventos")
async def eventos(desde: int = 0, execucao: str | None = None, nivel: str | None = None, limite: int = 500):
    return {"ok": True, "ultimo": registro.ultimo_seq(),
            "eventos": registro.eventos(desde, execucao, nivel, min(limite, 5000))}


@router.get("/anexos/{execucao}/{arquivo}")
async def anexo(execucao: str, arquivo: str):
    """Print (.png) ou HTML da página no momento de um erro (aparece na sub-aba Logs)."""
    caminho = depuracao.caminho(f"{execucao}/{arquivo}")
    if not caminho:
        raise HTTPException(404, "anexo não encontrado")
    return FileResponse(caminho)


@router.delete("/cache")
async def limpar_cache(modo: str = "simulacao"):
    if modo not in ("simulacao", "producao"):
        raise HTTPException(400, "modo deve ser 'simulacao' ou 'producao'")
    n = registro.limpar_cache(modo)
    registro.evento(f"Cache de itens processados ({modo}) limpo: {n} item(ns) serão processados de novo.",
                    nivel="aviso", tipo="config")
    return {"ok": True, "removidos": n}
