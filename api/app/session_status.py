"""
session_status.py
=================
Diz se a sessão de um certificado está ATIVA: abre a página de autorizações com os
cookies dela e lê a aba "Recebidas".

    tem algum CNPJ/CPF na lista   → active
    caiu no login / lista vazia    → inactive  (o motivo fica em "motivo")

Cada verificação também guarda a lista lida (usada na consulta de CNPJ), os cookies
renovados pelo servidor durante a visita e o HTML da página (para depuração).
"""

import asyncio
import logging
import time

from . import autorizacoes, certificados, navegador, store

logger = logging.getLogger("session_status")

# Uma verificação por certificado de cada vez; quem chegar durante uma verificação
# espera e reaproveita o resultado dela.
_locks: dict[int, asyncio.Lock] = {}


def _lock(session_id: int) -> asyncio.Lock:
    return _locks.setdefault(int(session_id), asyncio.Lock())


def tem_login(sessao: dict) -> bool:
    return bool(sessao.get("cookies"))


async def _capturar_storage(page, origin: str | None) -> tuple[dict | None, dict | None]:
    try:
        if not origin or not page.url.startswith(origin):
            return None, None
        dados = await page.evaluate(
            "() => ({ l: Object.assign({}, localStorage), s: Object.assign({}, sessionStorage) })")
        return dados["l"], dados["s"]
    except Exception:
        return None, None


async def verificar(session_id: int, max_idade_s: int = 0, desde_ts: float | None = None) -> dict:
    """Verifica a sessão, reaproveitando uma leitura que já sirva:
        desde_ts     leitura INICIADA depois deste instante (time.time()) — busca forçada:
                     os jobs de uma mesma leva compartilham a mesma leitura
        max_idade_s  leitura terminada há menos que isso (0 = sempre lê)"""
    session_id = int(session_id)
    async with _lock(session_id):
        sessao = store.ler(session_id)
        if desde_ts is not None:
            if (sessao.get("check_iniciado_ts") or 0) >= desde_ts:
                return sessao
        else:
            idade = store.idade_s(sessao.get("last_check_at"))
            if max_idade_s and idade is not None and idade <= max_idade_s:
                return sessao
        if not tem_login(sessao):
            return sessao   # "sem_login": nada para verificar

        iniciado_ts = time.time()

        login_lido = sessao.get("logged_in_at")
        try:
            async with navegador.contexto_da_sessao(sessao) as ctx:
                page    = await ctx.new_page()
                leitura = await autorizacoes.ler_recebidas(page)
                cookies_novos = await ctx.cookies() if leitura.estado == "ok" else None
                local, sess   = await _capturar_storage(page, sessao.get("origin"))
        except Exception as e:
            logger.exception(f"[session {session_id}] falha ao abrir o navegador")
            leitura = autorizacoes.Leitura("erro", detalhe=f"falha no navegador: {e}")
            cookies_novos = local = sess = None

        # Relê: um login novo pode ter chegado enquanto a página carregava
        atual = store.ler(session_id)
        if atual.get("logged_in_at") != login_lido:
            return atual

        ativa = leitura.estado == "ok" and len(leitura.recebidas) > 0
        if leitura.estado == "ok" and not leitura.recebidas:
            motivo = "a aba 'Recebidas' não trouxe nenhum CNPJ"
        else:
            motivo = None if ativa else (leitura.detalhe or leitura.estado)

        atual.update({
            "check_iniciado_ts": iniciado_ts,
            "last_check_at":  store.agora_iso(),
            "check_url":      leitura.url,
            "check_paginas":  leitura.paginas,
        })
        if leitura.estado == "ok":
            # completa: True = todas as situações lidas pelo filtro; None = só a lista sem filtro (≤ 100)
            atual["leitura_completa"] = leitura.completa
            atual["leitura_por_situacao"] = leitura.por_situacao
        if leitura.estado == "erro":
            # Falha nossa (rede, navegador): não condena a sessão, só registra
            atual["ultimo_erro"] = leitura.detalhe
            if atual.get("status") != "active":
                atual.update({"status": "inactive", "motivo": leitura.detalhe})
        else:
            atual.update({"status": "active" if ativa else "inactive", "motivo": motivo, "ultimo_erro": None})
        if ativa:
            atual["recebidas"]       = leitura.recebidas
            atual["total_recebidas"] = len(leitura.recebidas)
            if leitura.titular_cnpj:
                atual["titular_cnpj"] = leitura.titular_cnpj
            if cookies_novos:
                atual["cookies"] = cookies_novos
            if local is not None:
                atual["local_storage"] = local
            if sess is not None:
                atual["session_storage"] = sess
        store.gravar(session_id, atual)
        if leitura.html:
            store.gravar_html(session_id, leitura.html)

        cert = certificados.obter(session_id) or {}
        logger.info(f"[session {session_id} {cert.get('nome', '')}] {atual['status']}"
                    + (f" | {len(leitura.recebidas)} recebidas em {leitura.paginas} página(s)"
                       + {True: " (todas as situações)", False: " (leitura por situação INCOMPLETA)",
                          None: " (lista sem filtro: no máximo as últimas 100)"}[leitura.completa] if ativa
                       else f" | {atual.get('motivo')}"))
        return atual


async def verificar_todas(max_idade_s: int = 0, so_ativas: bool = False, desde_ts: float | None = None,
                          ao_concluir=None) -> dict[int, dict]:
    """ao_concluir(id, sessao) é chamado a cada certificado lido (progresso dos jobs)."""
    ids = [c["id"] for c in certificados.listar()]
    if so_ativas:
        ids = [i for i in ids if store.ler(i).get("status") == "active"]

    async def um(i):
        r = await verificar(i, max_idade_s, desde_ts)
        if ao_concluir:
            ao_concluir(i, r)
        return r

    resultados = await asyncio.gather(*(um(i) for i in ids))
    return dict(zip(ids, resultados))
