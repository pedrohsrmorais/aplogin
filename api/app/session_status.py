"""
session_status.py
=================
Diz se uma sessão (certificado + número da sessão) está ATIVA: abre a página de autorizações
com os cookies dela e lê a aba "Recebidas" (só a primeira página, MAX_PAGINAS).

    tem algum CNPJ/CPF na lista   → active
    caiu no login / lista vazia    → inactive  (o motivo fica em "motivo")

A visita também guarda os cookies e o storage renovados pelo servidor e o HTML da página
(para depuração).

Sessão OCUPADA (status "busy", reservada por uma automação) não é verificada: quem está com
ela é quem a usa. Enquanto uma sessão está sendo verificada, ela não é entregue em reservas
(reservas.py consulta em_verificacao()).
"""

import asyncio
import logging

from . import autorizacoes, certificados, navegador, store

logger = logging.getLogger("session_status")

Chave = tuple[int, int]          # (id do certificado, número da sessão)

# Uma verificação por sessão de cada vez; quem chegar durante uma verificação espera e
# reaproveita o resultado dela.
_locks: dict[Chave, asyncio.Lock] = {}
# Sessões com verificação já pedida, mas que ainda não pegaram o lock (ex.: reserva vencida).
_agendadas: set[Chave] = set()
_tarefas: set[asyncio.Task] = set()


def _chave(cert_id: int, sessao: int) -> Chave:
    return int(cert_id), int(sessao)


def _lock(chave: Chave) -> asyncio.Lock:
    return _locks.setdefault(chave, asyncio.Lock())


def em_verificacao(cert_id: int, sessao: int) -> bool:
    chave = _chave(cert_id, sessao)
    return chave in _agendadas or (chave in _locks and _locks[chave].locked())


def tem_login(sessao: dict) -> bool:
    return bool(sessao.get("cookies"))


def nome(cert_id: int, sessao: int) -> str:
    cert = certificados.obter(cert_id) or {}
    return f"{cert.get('nome', cert_id)} · sessão {sessao}"


async def _capturar_storage(page, origin: str | None) -> tuple[dict | None, dict | None]:
    try:
        if not origin or not page.url.startswith(origin):
            return None, None
        dados = await page.evaluate(
            "() => ({ l: Object.assign({}, localStorage), s: Object.assign({}, sessionStorage) })")
        return dados["l"], dados["s"]
    except Exception:
        return None, None


def agendar(cert_id: int, sessao: int, ao_concluir=None):
    """Verifica em segundo plano. A sessão já conta como "em verificação" (não é entregue
    em reservas) desde agora, antes de a tarefa começar."""
    chave = _chave(cert_id, sessao)
    _agendadas.add(chave)

    async def rodar():
        try:
            r = await verificar(*chave)
            if ao_concluir:
                ao_concluir(chave[0], chave[1], r)
        except Exception:
            logger.exception(f"[{nome(*chave)}] falha na verificação em segundo plano")
        finally:
            _agendadas.discard(chave)

    tarefa = asyncio.create_task(rodar())
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)


async def verificar(cert_id: int, sessao_n: int, max_idade_s: int = 0) -> dict:
    """Abre a página com a sessão e grava o status. max_idade_s > 0 reaproveita uma
    verificação terminada há menos que isso. Sessão ocupada ou sem login volta como está."""
    chave = _chave(cert_id, sessao_n)
    async with _lock(chave):
        _agendadas.discard(chave)
        sessao = store.ler(*chave)
        if sessao.get("status") == "busy" or not tem_login(sessao):
            return sessao
        idade = store.idade_s(sessao.get("last_check_at"))
        if max_idade_s and idade is not None and idade <= max_idade_s:
            return sessao

        login_lido = sessao.get("logged_in_at")
        try:
            async with navegador.contexto_da_sessao(sessao) as ctx:
                page    = await ctx.new_page()
                leitura = await autorizacoes.ler_recebidas(page)
                cookies_novos = await ctx.cookies() if leitura.estado == "ok" else None
                local, sess   = await _capturar_storage(page, sessao.get("origin"))
        except Exception as e:
            logger.exception(f"[{nome(*chave)}] falha ao abrir o navegador")
            leitura = autorizacoes.Leitura("erro", detalhe=f"falha no navegador: {e}")
            cookies_novos = local = sess = None

        # Relê: um login novo pode ter chegado enquanto a página carregava
        atual = store.ler(*chave)
        if atual.get("logged_in_at") != login_lido or atual.get("status") == "busy":
            return atual

        ativa = leitura.estado == "ok" and len(leitura.recebidas) > 0
        if leitura.estado == "ok" and not leitura.recebidas:
            motivo = "a aba 'Recebidas' não trouxe nenhum CNPJ"
        else:
            motivo = None if ativa else (leitura.detalhe or leitura.estado)

        atual.update({
            "last_check_at": store.agora_iso(),
            "check_url":     leitura.url,
        })
        if leitura.estado == "erro":
            # Falha nossa (rede, navegador): não condena a sessão, só registra
            atual["ultimo_erro"] = leitura.detalhe
            if atual.get("status") != "active":
                atual.update({"status": "inactive", "motivo": leitura.detalhe})
        else:
            atual.update({"status": "active" if ativa else "inactive", "motivo": motivo, "ultimo_erro": None})
        if ativa:
            if leitura.titular_cnpj:
                atual["titular_cnpj"] = leitura.titular_cnpj
            if cookies_novos:
                atual["cookies"] = cookies_novos
            if local is not None:
                atual["local_storage"] = local
            if sess is not None:
                atual["session_storage"] = sess
        store.gravar(*chave, atual)
        if leitura.html:
            store.gravar_html(*chave, leitura.html)

        logger.info(f"[{nome(*chave)}] {atual['status']}" + ("" if ativa else f" | {atual.get('motivo')}"))
        return atual


async def verificar_varias(chaves: list[Chave], ao_concluir=None) -> dict[Chave, dict]:
    """Verifica as sessões pedidas (o navegador limita quantas ao mesmo tempo: MAX_PARALELO).
    ao_concluir(cert_id, sessao, resultado) é chamado a cada uma que termina."""
    async def uma(chave):
        r = await verificar(*chave)
        if ao_concluir:
            ao_concluir(chave[0], chave[1], r)
        return r

    resultados = await asyncio.gather(*(uma(c) for c in chaves))
    return dict(zip(chaves, resultados))


def chaves(cert: dict | None = None, so_ativas: bool = False) -> list[Chave]:
    """Sessões de um certificado (ou de todos). so_ativas = só as ativas e livres (session renewer)."""
    pares = ([(cert, n) for n in certificados.numeros_sessoes(cert)] if cert else certificados.todas_sessoes())
    lista = [(c["id"], n) for c, n in pares]
    if so_ativas:
        lista = [k for k in lista if store.ler(*k).get("status") == "active"]
    return lista
