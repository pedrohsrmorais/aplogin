"""
executor.py
===========
Uma execução do RPA Proc: para cada certificado selecionado, com a SESSÃO DO APLOGIN
(sem login, sem tela), entra na aba Recebidas e faz a etapa final do RPA Proc Eletrônica:

  FASE 1  Em Análise  extrai (modal) → grava → valida no portal (só CNPJ, nunca CPF)
  FASE 2  Expirada    extrai (modal + Dados do Cancelamento)
  FASE 3  Cancelada   extrai (modal + Dados do Cancelamento)
  FASE 4  Ativa       extrai o PDF da procuração e audita os serviços

Plano: a lista "Recebidas" que o aplogin já leu do certificado diz o que existe e o que
está pendente (cache por cnpj + certificado_sessao + validade, como o cnpj_ja_processado
do RPA). A página é a fonte da verdade: item que aparece nela e não estava no espelho
também é processado.

Modos:
  simulacao  NÃO grava no banco e NÃO clica em Validar. Compara cada linha com o banco e
             registra o que faria (inseriria / atualizaria campos / igual ao banco).
  producao   grava (upsert em cnpj_certificados). Validar "Em Análise" só se ligado.
             Toda gravação passa pelo diário de desfazer (diario.py): a linha como estava ANTES
             vai para o disco antes de gravar. Sem conseguir ler o "antes", não grava.
             Linha IGUAL ao banco não é gravada: atualizado_em e origem (APLOGIN) só mudam
             quando o aplogin muda algum dado de verdade.

Segmentação: navegador próprio (aberto e fechado a cada execução), só LÊ as sessões do
aplogin (não muda status, cookies, espelho nem a fila de CNPJs).
"""

import asyncio
import logging
import os
import re
import time
from datetime import datetime
from uuid import uuid4

from playwright.async_api import async_playwright

from .. import certificados, config, navegador, store
from . import banco as banco_mod
from . import depuracao, diario, pdf, portal, regras, registro
from .certificados_proc import sessao_do_certificado

logger = logging.getLogger("rpa_proc")

FASES = ["Em Análise", "Expirada", "Cancelada", "Ativa"]
URL = os.getenv("RPA_PROC_URL") or config.URL_AUTORIZACOES


class Parar(Exception):
    """Pedido de parada (botão Parar ou fim da janela de horário)."""


def _so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


class Execucao:
    def __init__(self, cfg: dict, origem: str, certificados_ids: list[int] | None, fases: list[str] | None,
                 reprocessar: bool, janela_aberta=None):
        self.cfg = cfg
        self.modo = cfg["modo"]
        self.validar = cfg.get("validar_em_analise") and self.modo == "producao"
        self.proteger = cfg.get("proteger_servicos", True)
        self.origem_db = cfg.get("origem") or "APLOGIN"
        self.reprocessar = reprocessar
        self.janela_aberta = janela_aberta          # None = manual (ignora a janela)
        self.parar_pedido = asyncio.Event()
        self.banco = None
        ids = certificados_ids or cfg.get("certificados") or [c["id"] for c in certificados.listar()]
        self.certs = [c for c in certificados.listar() if c["id"] in ids]
        self.fases = [f for f in FASES if f in (fases or cfg.get("fases") or FASES)]
        self.info = {
            "id": datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:4],
            "inicio": registro.agora_iso(), "fim": None, "status": "rodando", "motivo": None,
            "origem": origem, "modo": self.modo, "validar_em_analise": bool(self.validar),
            "reprocessar": reprocessar, "fases": self.fases,
            "certificados": [{"id": c["id"], "nome": c["nome"], "status": "na fila"} for c in self.certs],
            "atual": None,
            "contagem": {"itens_vistos": 0, "processados": 0, "pulados_cache": 0, "gravados": 0,
                         "inseriria": 0, "atualizaria": 0, "igual": 0, "sem_comparacao": 0, "validados": 0,
                         "erros": 0},
        }

    # ── utilidades ───────────────────────────────────────────────────────────

    @property
    def id(self):
        return self.info["id"]

    def ev(self, msg, nivel="info", tipo="geral", **kw):
        logger.info(f"[{self.id}] {msg}")
        return registro.evento(msg, nivel=nivel, tipo=tipo, execucao=self.id, **kw)

    def conta(self, chave, n=1):
        self.info["contagem"][chave] += n

    def posicao(self, **kw):
        self.info["atual"] = {**(self.info.get("atual") or {}), **kw}

    def salvar(self):
        registro.salvar_execucao(self.info)

    def checar_parada(self):
        if self.parar_pedido.is_set():
            raise Parar("parada pedida pelo usuário")

    async def gravar_com_diario(self, op: str, chave: tuple, atual: dict | None, enviado: dict, gravar,
                                documento: str, nome: str | None):
        """Salva o "antes" no diário, grava, lê de volta e salva o "depois". Repassa o erro da gravação."""
        n = diario.antes(self.id, op, chave, atual, enviado, documento, nome)
        try:
            await asyncio.to_thread(gravar)
        except Exception as e:
            diario.depois(self.id, n, False, erro=str(e))
            raise
        try:
            depois = await asyncio.to_thread(self.banco.ler, *chave)
        except Exception as e:
            depois = None
            logger.warning(f"[{self.id}] não deu para ler de volta {chave} depois de gravar: {e}")
        diario.depois(self.id, n, True, depois)

    # ── execução ─────────────────────────────────────────────────────────────

    async def rodar(self):
        registro.nova_execucao(self.info)
        self.ev(f"Execução {self.id} iniciada ({self.info['origem']}) | modo {self.modo.upper()}"
                f"{' + VALIDAR Em Análise' if self.validar else ''} | {len(self.certs)} certificado(s) | "
                f"fases: {', '.join(self.fases)}" + (" | reprocessar tudo (ignora cache)" if self.reprocessar else ""),
                tipo="execucao")
        pw = browser = None
        try:
            self.banco = banco_mod.conectar()
            if self.banco is None:
                if self.modo == "producao":
                    raise RuntimeError("modo PRODUÇÃO sem banco configurado (DB_* ou NEXT_PUBLIC_SUPABASE_URL "
                                       "+ SUPABASE_SERVICE_ROLE_KEY no .env)")
                self.ev("Sem banco configurado: a simulação mostra o que gravaria, mas não compara com o banco.",
                        nivel="aviso", tipo="banco")
            else:
                self.ev(f"Banco: {self.banco.tipo}", tipo="banco")
            if self.modo == "producao":
                diario.abrir(self.id, "execucao", por=self.info["origem"],
                             descricao=f"Execução em produção ({len(self.certs)} certificado(s))")
            pw = await async_playwright().start()
            browser = await pw.chromium.launch(headless=config.HEADLESS, executable_path=config.CHROMIUM_PATH,
                                               args=navegador.ARGS)
            for i, cert in enumerate(self.certs):
                self.checar_parada()
                if self.janela_aberta and not self.janela_aberta():
                    raise Parar("a janela de horário terminou")
                await self.certificado(browser, cert, i)
            self.info["status"] = "concluida"
        except Parar as e:
            self.info.update({"status": "interrompida", "motivo": str(e)})
            self.ev(f"Execução interrompida: {e}", nivel="aviso", tipo="execucao")
        except Exception as e:
            logger.exception("falha na execução do RPA Proc")
            self.info.update({"status": "erro", "motivo": str(e)})
            self.ev(f"Execução falhou: {e}", nivel="erro", tipo="execucao")
        finally:
            if browser:
                try:
                    await browser.close()
                except Exception:
                    pass
            if pw:
                await pw.stop()
            self.info.update({"fim": registro.agora_iso(), "atual": None})
            for c in self.info["certificados"]:
                if c["status"] in ("na fila", "rodando"):
                    c["status"] = "não processado" if c["status"] == "na fila" else "interrompido"
            self.salvar()
            k = self.info["contagem"]
            self.ev(f"Execução {self.id} {self.info['status']}: {k['processados']} processado(s), "
                    f"{k['pulados_cache']} já em dia (cache), "
                    + (f"{k['gravados']} gravado(s), {k['igual']} igual(is) ao banco (nada gravado), {k['validados']} validado(s)"
                       if self.modo == "producao" else
                       f"simulação → inseriria {k['inseriria']}, atualizaria {k['atualizaria']}, igual {k['igual']}"
                       + (f", sem comparação {k['sem_comparacao']}" if k['sem_comparacao'] else ""))
                    + f", {k['erros']} erro(s).", nivel="erro" if self.info["status"] == "erro" else "info",
                    tipo="execucao")

    async def certificado(self, browser, cert: dict, indice: int):
        entrada = self.info["certificados"][indice]
        entrada["status"] = "rodando"
        nome_sessao, cert_id = sessao_do_certificado(cert)
        self.posicao(certificado=cert["nome"], fase=None, item=None)
        self.salvar()
        if not nome_sessao:
            entrada["status"] = "pulado: sem nome de sessão no banco"
            self.ev(f"{cert['nome']}: sem certificado_sessao mapeado (id_banco {cert.get('id_banco')}) — pulado.",
                    nivel="aviso", certificado=cert["nome"])
            return
        sessao = store.ler(cert["id"])
        if sessao.get("status") != "active" or not sessao.get("cookies"):
            entrada["status"] = "pulado: sessão inativa"
            self.ev(f"{cert['nome']}: sessão {sessao.get('status')} no aplogin — pulado (faça o login na aba Sessões).",
                    nivel="aviso", tipo="sessao", certificado=cert["nome"])
            return

        # Plano: o que o aplogin já sabe deste certificado
        espelho = sessao.get("recebidas") or []
        cache = registro.cache(self.modo)
        por_fase, pendentes = {}, 0
        for r in espelho:
            por_fase[r.get("situacao") or "?"] = por_fase.get(r.get("situacao") or "?", 0) + 1
            if self.pendente(cache, r["documento_digitos"], nome_sessao, r.get("validade"), r.get("situacao")):
                pendentes += 1
        completa = sessao.get("leitura_completa")
        aviso_espelho = ("" if completa else
                         " (ATENÇÃO: o espelho veio da lista sem filtro, que mostra só as últimas 100 — "
                         "a extração abaixo filtra por situação e percorre todas as páginas)" if completa is None else
                         " (ATENÇÃO: a última leitura por situação ficou incompleta)")
        self.ev(f"{cert['nome']} → sessão '{nome_sessao}': plano pelo espelho do aplogin — {len(espelho)} na aba "
                f"Recebidas ({', '.join(f'{k}: {v}' for k, v in sorted(por_fase.items()))}); "
                f"{pendentes} pendente(s) para este modo{aviso_espelho}.", tipo="plano", certificado=cert["nome"],
                dados={"por_situacao": por_fase, "pendentes": pendentes, "espelho_completo": completa})

        ctx = await navegador.criar_contexto(browser, sessao)
        page = None
        logger.debug(f"[{self.id}] {cert['nome']}: contexto criado com {len(sessao.get('cookies') or [])} cookie(s), "
                     f"user agent {'da sessão' if sessao.get('user_agent') else 'padrão'}")
        try:
            page = await ctx.new_page()
            await portal.abrir_recebidas(page, URL)
            self.ev(f"{cert['nome']}: aba Recebidas aberta com a sessão do aplogin.", certificado=cert["nome"])
            for fase in self.fases:
                self.checar_parada()
                self.posicao(fase=fase, item=None)
                self.salvar()
                if fase == "Em Análise":
                    await self.fase_em_analise(ctx, page, cert, nome_sessao, cert_id)
                else:
                    await self.fase_leitura(ctx, page, cert, nome_sessao, cert_id, fase)
            entrada["status"] = "concluido"
        except Parar:
            entrada["status"] = "interrompido"
            raise
        except portal.SessaoCaiu as e:
            entrada["status"] = "sessão caiu"
            self.conta("erros")
            anexo = await depuracao.capturar(page, self.id, f"{cert['nome']}_sessao_caiu")
            logger.error(f"[{self.id}] {cert['nome']}: a sessão caiu — {e}", extra={"anexo": anexo})
            self.ev(f"{cert['nome']}: a sessão caiu ({e}) — certificado interrompido.", nivel="erro",
                    tipo="sessao", certificado=cert["nome"], dados={"anexo": anexo} if anexo else None)
        except portal.PortalBloqueado as e:
            entrada["status"] = "portal bloqueou"
            self.conta("erros")
            anexo = await depuracao.capturar(page, self.id, f"{cert['nome']}_portal_bloqueado")
            logger.error(f"[{self.id}] {cert['nome']}: {e}", extra={"anexo": anexo})
            self.ev(f"{cert['nome']}: {e} — pulando para o próximo certificado.", nivel="erro",
                    certificado=cert["nome"], dados={"anexo": anexo} if anexo else None)
        except Exception as e:
            entrada["status"] = f"erro: {e}"[:120]
            self.conta("erros")
            anexo = await depuracao.capturar(page, self.id, f"{cert['nome']}_erro")
            logger.exception(f"[{self.id}] {cert['nome']}: erro no certificado (fase {self.info['atual'].get('fase')})",
                             extra={"anexo": anexo})
            self.ev(f"{cert['nome']}: erro — {e}", nivel="erro", certificado=cert["nome"],
                    dados={"anexo": anexo} if anexo else None)
        finally:
            await ctx.close()
            self.salvar()

    def pendente(self, cache, cnpj, sessao, validade, status) -> bool:
        """Mesma regra do cnpj_ja_processado: pula só se já foi extraído completo com o mesmo status."""
        if self.reprocessar:
            return True
        c = cache.get(registro.chave(cnpj, sessao, validade))
        if not c or not regras.extracao_completa(c.get("situacao_servicos")):
            return True
        return bool(status) and c.get("status") != status

    # ── fases ────────────────────────────────────────────────────────────────

    async def filtrar(self, page, cert, fase) -> int:
        sc = portal.escopo(page)
        await portal.abrir_filtros(sc)
        await portal.selecionar_situacao(page, sc, fase)
        de, ate, total = await portal.aplicar_filtro(sc)
        self.ev(f"{cert['nome']} [{fase}]: filtro aplicado — {total} item(ns).", certificado=cert["nome"], fase=fase)
        if total:
            await portal.setar_itens_por_pagina(page, sc, 100)
        return total

    async def proxima_pagina(self, page, sc, cert, fase, pagina: int) -> bool:
        """Avança a paginação. O contador "X-Y de TOTAL" é a referência: enquanto Y < TOTAL ainda
        há página, mesmo que o botão pareça desabilitado (tenta de novo uma vez antes de desistir)."""
        _de, ate, total = await portal.ler_indices(sc)
        falta = bool(total) and ate < total
        if not (await portal.ha_proxima_pagina(sc) or falta):
            return False
        for tentativa in (1, 2):
            try:
                if await portal.avancar_pagina(page, sc):
                    return True
            except Exception as e:
                logger.warning(f"[{self.id}] {cert['nome']} [{fase}]: falha ao ir para a página {pagina + 1} "
                               f"(tentativa {tentativa}): {e}")
            await portal.pausa(2)
        if falta:
            self.ev(f"{cert['nome']} [{fase}]: a paginação parou na página {pagina} ({ate} de {total}).",
                    nivel="erro", certificado=cert["nome"], fase=fase)
        return False

    def conferir_paginacao(self, cert, fase, total: int, vistos: set):
        """Ao fim da fase: quantas linhas diferentes passaram contra o total do contador do filtro."""
        if len(vistos) < total:
            self.ev(f"{cert['nome']} [{fase}]: só {len(vistos)} de {total} item(ns) passaram pela paginação.",
                    nivel="aviso", certificado=cert["nome"], fase=fase, dados={"vistos": len(vistos), "total": total})
        else:
            self.ev(f"{cert['nome']} [{fase}]: {len(vistos)} de {total} item(ns) percorridos.",
                    certificado=cert["nome"], fase=fase)

    async def fase_leitura(self, ctx, page, cert, sessao, cert_id, fase):
        """Expirada / Cancelada / Ativa: lista estável — filtra, 100/página, linha a linha, avança."""
        total = await self.filtrar(page, cert, fase)
        if not total:
            return
        sc = portal.escopo(page)
        pagina, vistos = 1, set()
        while True:
            await portal.checar_pagina(page)
            n = await portal.linhas(sc).count()
            for i in range(n):
                self.checar_parada()
                row = portal.linhas(sc).nth(i)
                vistos.add(await portal.chave_da_linha(row))
                await self.item(ctx, page, row, cert, sessao, cert_id, fase)
            if await self.proxima_pagina(page, sc, cert, fase, pagina):
                pagina += 1
                self.ev(f"{cert['nome']} [{fase}]: página {pagina}.", certificado=cert["nome"], fase=fase)
                continue
            break
        self.conferir_paginacao(cert, fase, total, vistos)

    async def fase_em_analise(self, ctx, page, cert, sessao, cert_id):
        """Lista MUTÁVEL (validar um CNPJ o tira da lista; CPF fica). Igual ao RPA: conjunto
        'handled' de (documento, validade) em vez de índice fixo. Validar SÓ CNPJ, NUNCA CPF."""
        total = await self.filtrar(page, cert, "Em Análise")
        if not total:
            return
        sc = portal.escopo(page)
        tratados, it, max_iter, pagina = set(), 0, total * 3 + 50, 1
        while it < max_iter:
            it += 1
            self.checar_parada()
            await portal.checar_pagina(page)
            alvo = None
            for i in range(await portal.linhas(sc).count()):
                chave = await portal.chave_da_linha(portal.linhas(sc).nth(i))
                if chave[0] and chave not in tratados:
                    alvo = (i, chave)
                    break
            if alvo is None:
                if await self.proxima_pagina(page, sc, cert, "Em Análise", pagina):
                    pagina += 1
                    self.ev(f"{cert['nome']} [Em Análise]: página {pagina}.", certificado=cert["nome"],
                            fase="Em Análise")
                    continue
                break
            idx, chave = alvo
            tratados.add(chave)
            r = await self.item(ctx, page, portal.linhas(sc).nth(idx), cert, sessao, cert_id, "Em Análise")
            if r is None:
                continue
            await self.validar_item(page, sc, idx, chave, r, cert, sessao, cert_id)
        if it >= max_iter:
            self.ev(f"{cert['nome']} [Em Análise]: limite de iterações atingido (guarda anti-loop).",
                    nivel="aviso", certificado=cert["nome"], fase="Em Análise")
        self.conferir_paginacao(cert, "Em Análise", total, tratados)

    async def validar_item(self, page, sc, idx, chave, r, cert, sessao, cert_id):
        documento, validade = r["documento"], r["validade"]
        base = dict(certificado=cert["nome"], fase="Em Análise", documento=documento, validade=validade)
        if not regras._eh_cnpj(documento):
            self.ev(f"{documento} é CPF — extraído mas NÃO validado (regra de negócio).", tipo="validacao", **base)
            return
        if self.modo != "producao":
            self.ev(f"SIMULAÇÃO: validaria {documento} no portal (Em Análise → Ativa).", nivel="simulacao",
                    tipo="validacao", **base)
            return
        if not self.validar:
            self.ev(f"{documento}: 'Validar Em Análise' desligado — não clicou em Validar.", tipo="validacao", **base)
            return
        if not r.get("gravado"):
            self.ev(f"ABORTANDO VALIDAÇÃO de {documento}: o registro não foi gravado no banco.", nivel="erro",
                    tipo="validacao", **base)
            return
        row = portal.linhas(sc).nth(idx)
        if await portal.chave_da_linha(row) != chave:       # o DOM recicla linhas: confere antes de clicar
            self.ev(f"{documento}: a linha mudou de lugar antes de validar — não validado nesta rodada.",
                    nivel="aviso", tipo="validacao", **base)
            return
        confirmar = await portal.abrir_validacao(page, row)
        if confirmar is None:
            self.ev(f"{documento}: botão Validar/Confirmar não encontrado.", nivel="aviso", tipo="validacao", **base)
            await page.keyboard.press("Escape")
            return
        await confirmar.click()
        await portal.pausa(3)
        self.conta("validados")
        self.ev(f"VALIDADO no portal: {documento} (Em Análise → Ativa).", nivel="acao", tipo="validacao", **base)
        agora = registro.agora_iso()
        cnpj = _so_digitos(documento)
        try:
            chave = (cnpj, sessao, validade)
            atual = await asyncio.to_thread(self.banco.ler, *chave)
            await self.gravar_com_diario(
                "status", chave, atual, {"status_procuracao": "Ativa", "atualizado_em": agora, "origem": self.origem_db},
                lambda: self.banco.atualizar_status(cnpj, sessao, validade, "Ativa", cert_id, agora, self.origem_db),
                documento, (atual or {}).get("nome_empresa"))
            logger.info(f"[{self.id}] banco UPDATE status=Ativa ok ({cnpj}, {sessao}, {validade})")
            self.ev(f"Banco: status de {documento} atualizado para Ativa.", nivel="acao", tipo="banco", **base)
        except Exception as e:
            logger.exception(f"[{self.id}] banco UPDATE status=Ativa FALHOU ({cnpj}, {sessao}, {validade})")
            self.conta("erros")
            self.ev(f"Banco: falha ao atualizar o status de {documento} para Ativa: {e}", nivel="erro",
                    tipo="banco", **base)
        registro.marcar_processado(self.modo, cnpj, sessao, validade, "Ativa", r["situacao_servicos"])

    # ── um item (uma procuração) ─────────────────────────────────────────────

    async def item(self, ctx, page, row, cert, sessao, cert_id, fase) -> dict | None:
        """Extrai, monta a linha do banco e grava (produção) ou compara (simulação)."""
        self.conta("itens_vistos")
        try:
            linha_portal = await portal.dados_da_linha(row)
        except Exception as e:
            self.conta("erros")
            self.ev(f"[{fase}] falha ao ler uma linha da tabela: {e}", nivel="erro", certificado=cert["nome"], fase=fase)
            return None
        documento, validade, nome = linha_portal["documento"], linha_portal["validade"], linha_portal["nome"]
        cnpj = _so_digitos(documento)
        base = dict(certificado=cert["nome"], fase=fase, documento=documento, validade=validade)
        self.posicao(item=f"{nome} ({documento})")
        if not cnpj:
            self.conta("erros")
            self.ev(f"[{fase}] linha sem CNPJ/CPF reconhecível: {linha_portal['texto'][:120]}", nivel="aviso", **base)
            return None
        if not self.pendente(registro.cache(self.modo), cnpj, sessao, validade, fase):
            self.conta("pulados_cache")
            return {"documento": documento, "validade": validade, "gravado": True, "cache": True,
                    "situacao_servicos": registro.cache(self.modo)[registro.chave(cnpj, sessao, validade)]
                    .get("situacao_servicos")}

        inicio_item = time.monotonic()
        logger.debug(f"[{self.id}] [{fase}] item: {nome} ({documento}) val. {validade}")
        try:
            metodo = "modal"
            lista, texto = [], ""
            if fase == "Ativa":
                pdf_bytes = await portal.capturar_pdf(ctx, page, row)
                texto, metodo = await asyncio.to_thread(pdf.extrair_texto, pdf_bytes)
                metodo = f"pdf/{metodo}"
                if metodo != "pdf/fitz" and metodo != "pdf/pypdf" and metodo != "pdf/ocr":
                    debug = pdf.salvar_debug(registro.pasta() / "debug_pdfs", pdf_bytes or b"", texto, documento)
                    self.ev(f"[Ativa] {documento}: texto do PDF insuficiente ({metodo})"
                            + (f" — artefatos em {debug}" if debug else ""), nivel="aviso", tipo="pdf", **base)
            else:
                texto, lista = await portal.ler_modal(page, row, regras.texto_indica_todos_servicos)
        except (portal.SessaoCaiu, portal.PortalBloqueado, Parar):
            raise
        except Exception as e:
            self.conta("erros")
            anexo = await depuracao.capturar(page, self.id, f"{fase}_{cnpj}_documento")
            logger.exception(f"[{self.id}] [{fase}] {documento}: falha ao abrir o documento", extra={"anexo": anexo})
            self.ev(f"[{fase}] {nome} ({documento}): falha ao abrir o documento — {e}", nivel="erro", **base,
                    dados={"anexo": anexo} if anexo else None)
            try:
                await page.keyboard.press("Escape")
            except Exception:
                pass
            return None

        # Regras de negócio (portadas sem alteração)
        situacao, faltantes = regras.auditar_servicos(lista, texto, regras.SERVICOS_MESTRE)
        dados_cancel = regras._extrair_secao_cancelamento(texto) if fase in ("Cancelada", "Expirada") else ""
        data_proc = (regras._extrair_inicio_vigencia(texto) if fase == "Em Análise"
                     else regras._extrair_data_rodape(texto))
        reg = {
            "Certificado_Sessao": sessao, "Status_Procuracao": fase, "De_Quem": nome,
            "CNPJ_CPF_Origem": documento, "Validade": validade, "Situacao_Servicos": situacao,
            "Servicos_Faltantes": faltantes, "Dados_Cancelamento": dados_cancel or "N/A",
            "Data_Procuracao": data_proc.isoformat() if data_proc else "",
        }
        linha = regras.montar_linha(reg, sessao, cert_id, registro.agora_iso(), self.origem_db)

        # Banco: ler o que existe (comparação / proteção)
        atual, erro_leitura = None, None
        if self.banco:
            t0 = time.monotonic()
            try:
                atual = await asyncio.to_thread(self.banco.ler, linha["cnpj"], sessao, validade)
                logger.debug(f"[{self.id}] banco SELECT ({linha['cnpj']}, {sessao}, {validade}): "
                             f"{'linha existe' if atual else 'não existe'} ({time.monotonic() - t0:.2f}s)")
            except Exception as e:
                erro_leitura = str(e)
                logger.exception(f"[{self.id}] banco SELECT falhou ({linha['cnpj']}, {sessao}, {validade})")
        protegido = False
        if (self.proteger and atual and situacao.strip() in regras.SITUACOES_INCOMPLETAS
                and (atual.get("todos_servicos") or atual.get("servicos"))):
            # Extração falhou agora, mas o banco tem os serviços: não apaga (proteção do aplogin)
            for campo in ("todos_servicos", "servicos", "servicos_faltantes"):
                linha[campo] = atual.get(campo)
            protegido = True
        dif = banco_mod.diferencas(linha, atual)
        acao = "inserir" if (self.banco and atual is None and not erro_leitura) else ("atualizar" if dif else "igual")
        if erro_leitura:
            acao = "desconhecido"
        if not self.banco:
            acao = "sem_banco"

        resumo_serv = ("Todos os serviços" if linha["todos_servicos"] else
                       situacao.strip() if situacao.strip() in regras.SITUACOES_INCOMPLETAS else
                       f"{len(linha['servicos'])} serviço(s), {len(linha['servicos_faltantes'])} faltante(s)")
        gravado, erro_gravar = False, None
        sem_mudanca = self.modo == "producao" and acao == "igual"
        if sem_mudanca:
            # Nada a mudar: não grava (não troca atualizado_em nem marca a origem como APLOGIN)
            self.conta("igual")
            logger.debug(f"[{self.id}] ({linha['cnpj']}, {sessao}, {validade}) igual ao banco — nada gravado")
        elif self.modo == "producao" and erro_leitura:
            # Sem o "antes" não dá para desfazer depois: não grava (fica para a próxima execução)
            erro_gravar = f"não gravado: não deu para ler a linha atual no banco ({erro_leitura})"
            self.conta("erros")
        elif self.modo == "producao":
            t0 = time.monotonic()
            try:
                await self.gravar_com_diario("upsert", (linha["cnpj"], sessao, validade), atual, linha,
                                             lambda: self.banco.upsert([linha]), documento, nome)
                gravado = True
                self.conta("gravados")
                logger.info(f"[{self.id}] banco UPSERT ok ({linha['cnpj']}, {sessao}, {validade}) — {acao}"
                            + (f" {', '.join(dif)}" if dif else "") + f" ({time.monotonic() - t0:.2f}s)")
            except Exception as e:
                erro_gravar = str(e)
                self.conta("erros")
                logger.exception(f"[{self.id}] banco UPSERT FALHOU ({linha['cnpj']}, {sessao}, {validade})")
        else:
            self.conta({"inserir": "inseriria", "atualizar": "atualizaria", "igual": "igual"}.get(acao, "sem_comparacao"))

        self.conta("processados")
        # Cache: só o que ficou registrado (produção = gravado; simulação = processado)
        if gravado or sem_mudanca or self.modo != "producao":
            registro.marcar_processado(self.modo, linha["cnpj"], sessao, validade, fase, situacao)

        texto_acao = {"inserir": "linha NOVA", "atualizar": f"atualiza {', '.join(dif)}", "igual": "igual ao banco",
                      "desconhecido": f"não deu para ler o banco antes ({erro_leitura})", "sem_banco": "?"}[acao]
        if sem_mudanca:
            msg, nivel = "igual ao banco — nada gravado", "info"
        elif self.modo == "producao":
            msg = (f"GRAVADO ({texto_acao})" if gravado else f"FALHA AO GRAVAR: {erro_gravar}")
            nivel = "acao" if gravado else "erro"
        else:
            msg = {"inserir": "SIMULAÇÃO: inseriria linha nova", "atualizar": f"SIMULAÇÃO: atualizaria {', '.join(dif)}",
                   "igual": "SIMULAÇÃO: igual ao banco",
                   "desconhecido": f"SIMULAÇÃO: não deu para ler o banco ({erro_leitura})",
                   "sem_banco": "SIMULAÇÃO: gravaria (sem banco configurado para comparar)"}[acao]
            nivel = "simulacao"
        self.ev(f"[{fase}] {nome} ({documento}) val. {validade} — {resumo_serv} — {msg}"
                + (" — serviços do banco PRESERVADOS (extração atual incompleta)" if protegido else ""),
                nivel=nivel, tipo="item", **base, dados={"diferencas": dif} if dif else None)
        logger.debug(f"[{self.id}] [{fase}] {documento}: {metodo}, situação '{situacao.splitlines()[0][:40] if situacao else ''}', "
                     f"data {reg['Data_Procuracao'] or '—'}, ação {acao}, {time.monotonic() - inicio_item:.1f}s")
        registro.resultado(self.id, {
            "ts": registro.agora_iso(), "certificado": cert["nome"], "certificado_sessao": sessao, "fase": fase,
            "documento": documento, "nome": nome, "validade": validade, "metodo": metodo,
            "situacao_servicos": situacao, "servicos_faltantes": faltantes, "dados_cancelamento": dados_cancel,
            "data_procuracao": reg["Data_Procuracao"], "linha": linha, "acao": acao, "diferencas": dif,
            "antes": atual, "banco_lido": bool(self.banco) and not erro_leitura,
            "protegido": protegido, "modo": self.modo, "gravado": gravado, "erro": erro_gravar,
            "sem_mudanca": sem_mudanca,
        })
        return {"documento": documento, "validade": validade, "gravado": gravado or sem_mudanca,
                "situacao_servicos": situacao}
