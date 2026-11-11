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
  GET    /api/rpa-proc/eventos?desde=&execucao=&nivel=   linha do tempo (para acompanhar ao vivo)
  GET    /api/rpa-proc/anexos/{exec}/{arquivo}   print/HTML do navegador no momento de um erro
  DELETE /api/rpa-proc/cache?modo=simulacao      esquece o que já foi processado (re-processa tudo)
"""

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import aplogs
from . import agendador, depuracao, registro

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
    return {"ok": True, "resultados": registro.resultados(exec_id)}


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
