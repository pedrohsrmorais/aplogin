"""
aplicar.py
==========
Ações manuais sobre o banco, a partir da tela (app ou web):

  gravar_selecionados   "ok, então faça isso": grava no banco itens escolhidos de uma SIMULAÇÃO.
                        Sempre em dois passos: a prévia (confirmar=False) mostra o que vai mudar
                        AGORA e se a linha mudou no banco desde a simulação (conflito); confirmar=True
                        grava, com diário de desfazer próprio (apl-...).
  desfazer              volta (todas ou só algumas) gravações de um diário: de uma execução em
                        produção ou de um "gravar selecionados". Também com prévia.

O "Validar" no portal (Em Análise → Ativa) não é feito por aqui: ele precisa do navegador e só
acontece numa execução em produção.
"""

import asyncio
import logging
from collections import Counter

from . import agendador, diario, regras, registro
from . import banco as banco_mod

logger = logging.getLogger("rpa_proc")
_lock = asyncio.Lock()          # uma ação manual no banco de cada vez


class Recusado(Exception):
    """Pedido que não pode ser atendido (mensagem para o usuário)."""


def _banco():
    banco = banco_mod.conectar()
    if banco is None:
        raise Recusado("Sem banco configurado (DB_* ou NEXT_PUBLIC_SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY no .env)")
    return banco


# ── Gravar itens de uma simulação ─────────────────────────────────────────────

async def gravar_selecionados(exec_id: str, itens: list[int], confirmar: bool, forcar: bool,
                              usuario: str | None) -> dict:
    execucao = registro.execucao(exec_id)
    if not execucao:
        raise Recusado("Execução não encontrada")
    if execucao.get("modo") != "simulacao":
        raise Recusado("Só itens de uma SIMULAÇÃO podem ser gravados por aqui (a produção já gravou)")
    if not itens:
        raise Recusado("Escolha pelo menos um item")
    resultados = registro.resultados(exec_id)
    banco = _banco()
    proteger = agendador.config().get("proteger_servicos", True)

    async with _lock:
        aplicados = registro.aplicados(exec_id)
        diario_id = diario.novo_id_aplicacao() if confirmar else None
        saida = []
        for idx in dict.fromkeys(itens):              # sem repetir, na ordem pedida
            if not 0 <= idx < len(resultados):
                saida.append({"idx": idx, "resultado": "invalido", "motivo": "item não existe nesta execução"})
                continue
            r = resultados[idx]
            item = {"idx": idx, "documento": r.get("documento"), "nome": r.get("nome"), "validade": r.get("validade"),
                    "certificado": r.get("certificado"), "certificado_sessao": r.get("certificado_sessao"),
                    "fase": r.get("fase")}
            ja = aplicados.get(str(idx))
            if ja and ja.get("ok"):
                saida.append({**item, "resultado": "ja_gravado",
                              "motivo": f"já gravado em {ja.get('ts')} por {ja.get('por') or '?'} ({ja.get('diario')})"})
                continue
            linha = r.get("linha")
            if not linha:
                saida.append({**item, "resultado": "sem_linha", "motivo": (
                    "este item não vai sozinho para o banco (Em Análise, ou Ativa que entra na linha consolidada "
                    "do CNPJ: grave a linha consolidada)" if r.get("acao") in ("nao_grava", "lida")
                    else "a simulação não montou a linha")})
                continue
            chave = (linha["cnpj"], linha["certificado_sessao"], linha["validade"])
            try:
                atual = await asyncio.to_thread(banco.ler, *chave)
            except Exception as e:
                saida.append({**item, "resultado": "erro", "motivo": f"não deu para ler o banco agora: {e}"})
                continue

            nova = {**linha, "atualizado_em": registro.agora_iso()}
            protegido = False
            if (proteger and atual and (r.get("situacao_servicos") or "").strip() in regras.SITUACOES_INCOMPLETAS
                    and (atual.get("todos_servicos") or atual.get("servicos"))):
                for campo in ("todos_servicos", "servicos", "servicos_faltantes"):
                    nova[campo] = atual.get(campo)
                protegido = True
            dif = banco_mod.diferencas(nova, atual)
            acao = "inserir" if atual is None else ("atualizar" if dif else "igual")
            if acao == "inserir" and r.get("so_atualiza"):
                saida.append({**item, "resultado": "nao_existe",
                              "motivo": "não existe no banco (Expirada/Cancelada só atualizam linhas existentes)"})
                continue
            conflito = None
            if r.get("banco_lido") and "antes" in r:
                if not banco_mod.mesma_linha(atual, r["antes"]):
                    mudou = sorted(banco_mod.diferencas_completas(r["antes"], atual)) if atual and r["antes"] else []
                    conflito = ("a linha mudou no banco depois da simulação"
                                + (f" ({', '.join(mudou)})" if mudou else
                                   " (foi criada)" if r["antes"] is None else " (foi apagada)"))
            aviso = None if r.get("banco_lido") else "a simulação não leu o banco: a comparação acima é de agora"
            item.update({"acao": acao, "diferencas": dif, "conflito": conflito, "aviso": aviso,
                         "protegido": protegido, "antes": atual, "linha": nova})
            if acao == "igual":
                item["resultado"] = "igual"
            elif conflito and not forcar:
                item["resultado"] = "conflito"
            else:
                item["resultado"] = "gravar"

            if confirmar and item["resultado"] == "gravar":
                diario.abrir(diario_id, "aplicacao", por=usuario, simulacao=exec_id,
                             descricao=f"Itens da simulação {exec_id} gravados à mão")
                n = diario.antes(diario_id, "upsert", chave, atual, nova, r.get("documento"), r.get("nome"))
                try:
                    await asyncio.to_thread(banco.upsert, [nova])
                except Exception as e:
                    diario.depois(diario_id, n, False, erro=str(e))
                    registro.marcar_aplicado(exec_id, idx, {"diario": diario_id, "ts": registro.agora_iso(),
                                                            "por": usuario, "ok": False, "erro": str(e)})
                    logger.exception(f"[{diario_id}] UPSERT FALHOU {chave}")
                    item.update({"resultado": "erro", "motivo": str(e)})
                    saida.append(item)
                    continue
                try:
                    depois = await asyncio.to_thread(banco.ler, *chave)
                except Exception:
                    depois = None
                diario.depois(diario_id, n, True, depois)
                registro.marcar_aplicado(exec_id, idx, {"diario": diario_id, "ts": registro.agora_iso(),
                                                        "por": usuario, "ok": True, "acao": acao})
                # A produção não precisa refazer este item (mesma regra de quando ela grava)
                registro.marcar_processado("producao", chave[0], chave[1], chave[2], r.get("fase"),
                                           r.get("situacao_servicos") or "")
                logger.info(f"[{diario_id}] GRAVADO {r.get('documento')} {chave} ({acao}"
                            + (f": {', '.join(dif)}" if dif else "") + f") por {usuario or '?'}")
                item["resultado"] = "gravado"
            saida.append(item)

        contagem = dict(Counter(i["resultado"] for i in saida))
        if confirmar and contagem.get("gravado"):
            registro.evento(f"{usuario or 'Alguém'} gravou no banco {contagem['gravado']} item(ns) da simulação "
                            f"{exec_id} (diário de desfazer {diario_id})"
                            + (f"; {contagem['conflito']} pulado(s) por conflito" if contagem.get("conflito") else "")
                            + (f"; {contagem['erro']} com erro" if contagem.get("erro") else "") + ".",
                            nivel="acao", tipo="banco")
        return {"diario": diario_id if confirmar and contagem.get("gravado") else None,
                "confirmado": confirmar, "contagem": contagem, "itens": saida}


# ── Desfazer ──────────────────────────────────────────────────────────────────

async def desfazer(diario_id: str, itens: list[int] | None, confirmar: bool, usuario: str | None,
                   so_sem_mudanca: bool = False) -> dict:
    info = diario.obter(diario_id)
    if not info:
        raise Recusado("Diário de desfazer não encontrado")
    rodando = agendador.rodando()
    if rodando and rodando.id == diario_id:
        raise Recusado("Esta execução ainda está rodando: pare ou espere terminar antes de desfazer")
    banco = _banco()
    async with _lock:
        lista = await asyncio.to_thread(diario.desfazer, diario_id, banco, itens or None, confirmar, usuario,
                                        so_sem_mudanca)
    contagem = dict(Counter(i["resultado"] for i in lista))
    if confirmar and lista:
        nivel = "acao" if contagem.get("ok") else "aviso"
        registro.evento(f"{usuario or 'Alguém'} desfez {contagem.get('ok', 0)} gravação(ões) do diário {diario_id}"
                        + (f"; {contagem['conflito']} em conflito (a linha mudou depois: não mexeu)"
                           if contagem.get("conflito") else "")
                        + (f"; {contagem['sumiu']} não existe(m) mais" if contagem.get("sumiu") else "") + ".",
                        nivel=nivel, tipo="banco")
    return {"diario": diario.obter(diario_id), "confirmado": confirmar, "contagem": contagem, "itens": lista}
