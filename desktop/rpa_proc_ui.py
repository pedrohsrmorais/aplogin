"""
rpa_proc_ui.py
==============
Página "RPA Proc" do app desktop (fluxo à parte do resto do app).

Sub-abas:
  Painel      liga/desliga, modo (Simulação / Produção), Validar "Em Análise", janela de
              horário, intervalo, fases, certificados; estado atual; Executar agora / Parar
  Execuções   histórico (contadores de cada execução); duplo clique abre Eventos/Resultados dela
  Eventos     TUDO que rolou / está rolando, ao vivo (filtro por execução e nível)
  Resultados  cada procuração processada: dados extraídos e o que foi (ou seria) gravado no banco.
              Numa SIMULAÇÃO, "Gravar selecionados no banco..." grava os itens escolhidos (com prévia)
  Desfazer    cada gravação no banco (execuções em produção e gravações à mão), como era antes e
              como ficou; desfaz todas ou só as escolhidas (com prévia) e salva o SQL de desfazer
  Logs        log técnico de TUDO que roda na API (RPA passo a passo, banco, sessões, fila), com o erro
              completo e o print/HTML do navegador headless no momento de cada erro

Fala só com /api/rpa-proc/* (usa self.api, self._tabela, self.em_thread e self.status da janela).
"""

import io
import json
import time
from datetime import datetime, timezone
from tkinter import filedialog, messagebox

import customtkinter as ctk

SUBABAS = ["Painel", "Execuções", "Eventos", "Resultados", "Desfazer", "Logs"]
NIVEIS_LOG = {"tudo (debug)": "DEBUG", "info e acima": "INFO", "avisos e erros": "WARNING", "só erros": "ERROR"}
ORDEM_LOG = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
MAX_LOGS_TELA = 10000
FASES = ["Em Análise", "Expirada", "Cancelada", "Ativa"]
NIVEIS = ["todos", "acao", "simulacao", "aviso", "erro", "info"]
ROTULO_NIVEL = {"acao": "AÇÃO", "simulacao": "SIMULAÇÃO", "aviso": "AVISO", "erro": "ERRO", "info": "info"}
INTERVALO_MS = 2000
MAX_EVENTOS_TELA = 5000
ROTULO_STATUS = {"concluida": "concluída", "interrompida": "interrompida", "erro": "erro", "rodando": "rodando"}
COR_VERDE, COR_VERMELHO, COR_AZUL, COR_LARANJA = "#2e9e5b", "#c0392b", "#1a6aad", "#d68910"


def _data(iso: str | None) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return iso
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone().strftime("%d/%m %H:%M:%S")


def _duracao(ini: str | None, fim: str | None) -> str:
    try:
        a = datetime.fromisoformat(ini)
        b = datetime.fromisoformat(fim) if fim else datetime.now(timezone.utc)
        s = int((b - a).total_seconds())
        return f"{s // 3600}h{s % 3600 // 60:02d}m" if s >= 3600 else f"{s // 60}m{s % 60:02d}s"
    except Exception:
        return ""


def _resumo_contagem(e: dict) -> str:
    k = e.get("contagem") or {}
    if e.get("modo") == "producao":
        return (f"gravados {k.get('gravados', 0)} · iguais {k.get('igual', 0)} · validados {k.get('validados', 0)}"
                + (f" · CNPJ já existia {k['cnpj_ja_existe']}" if k.get("cnpj_ja_existe") else ""))
    return (f"inseriria {k.get('inseriria', 0)} · atualizaria {k.get('atualizaria', 0)} · igual {k.get('igual', 0)}"
            + (f" · sem comparação {k['sem_comparacao']}" if k.get("sem_comparacao") else "")
            + (f" · CNPJ já existia {k['cnpj_ja_existe']}" if k.get("cnpj_ja_existe") else ""))



def _texto_aplogs(a: dict | None) -> str:
    """Linha do painel: a rotina e as execuções vão para a aplogs?"""
    if not a or not a.get("ativo"):
        return "aplogs: desligada (APLOGS_URL e APLOGS_KEY no .env da API)"
    if a.get("conectado") is False:
        return f"aplogs: SEM CONEXÃO com {a.get('url')} (tentando de novo)"
    return f"aplogs: {'conectada' if a.get('conectado') else 'conectando'} — {a.get('url')}"

class PaginaRpaProc:
    """Mixin da janela principal (App)."""

    # ── montagem ─────────────────────────────────────────────────────────────

    def _montar_aba_rpa(self, aba):
        self._rpa = {"status": None, "seq": 0, "eventos": [], "execucoes": [], "cfg_carregada": False,
                     "logs": [], "log_seq": 0, "log_modulos": [],
                     "consultando": False, "ultima_lista": 0.0, "resultados_de": None, "sub": "Painel"}
        topo = ctk.CTkFrame(aba, fg_color="transparent")
        topo.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(topo, text="RPA Proc", font=ctk.CTkFont(size=20, weight="bold")).pack(side="left", padx=(0, 12))
        self._rpa_pill = ctk.CTkLabel(topo, text="  —  ", corner_radius=8, fg_color="gray40", text_color="white",
                                      font=ctk.CTkFont(weight="bold"))
        self._rpa_pill.pack(side="left")
        self._rpa_sub = ctk.CTkSegmentedButton(topo, values=SUBABAS, command=self._rpa_mostrar_sub)
        self._rpa_sub.pack(side="right")
        self._rpa_sub.set("Painel")

        corpo = ctk.CTkFrame(aba, fg_color="transparent")
        corpo.pack(fill="both", expand=True)
        corpo.grid_rowconfigure(0, weight=1)
        corpo.grid_columnconfigure(0, weight=1)
        self._rpa_paginas = {}
        for nome, montar in (("Painel", self._rpa_montar_painel), ("Execuções", self._rpa_montar_execucoes),
                             ("Eventos", self._rpa_montar_eventos), ("Resultados", self._rpa_montar_resultados),
                             ("Desfazer", self._rpa_montar_desfazer), ("Logs", self._rpa_montar_logs)):
            f = ctk.CTkFrame(corpo, fg_color="transparent")
            f.grid(row=0, column=0, sticky="nsew")
            montar(f)
            self._rpa_paginas[nome] = f
        self._rpa_paginas["Painel"].tkraise()

    def _rpa_montar_painel(self, f):
        f.grid_columnconfigure(0, weight=3)
        f.grid_columnconfigure(1, weight=2)
        f.grid_rowconfigure(0, weight=1)
        cfg = ctk.CTkScrollableFrame(f, label_text="Configuração")
        cfg.grid(row=0, column=0, sticky="nsew", padx=(0, 8))
        est = ctk.CTkFrame(f)
        est.grid(row=0, column=1, sticky="nsew")

        self._rpa_ligado = ctk.CTkSwitch(cfg, text="RPA ligado (executa sozinho dentro da janela de horário)",
                                         font=ctk.CTkFont(weight="bold"))
        self._rpa_ligado.pack(anchor="w", padx=10, pady=(8, 10))

        ctk.CTkLabel(cfg, text="Modo", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=10)
        self._rpa_modo = ctk.CTkSegmentedButton(cfg, values=["Simulação", "Produção"], command=self._rpa_ao_mudar_modo)
        self._rpa_modo.pack(anchor="w", padx=10, pady=(2, 2))
        self._rpa_modo.set("Simulação")
        ctk.CTkLabel(cfg, justify="left", anchor="w", wraplength=420, text_color="gray60", text=(
            "Simulação: faz tudo, mas NÃO grava no banco e NÃO clica em Validar — compara cada procuração com o "
            "banco e mostra o que faria (use para validar o robô novo antes de desligar o antigo).\n"
            "Produção: grava em cnpj_certificados — Ativas numa linha por CNPJ; Expirada/Cancelada só atualizam linhas existentes; Em Análise não grava.")).pack(anchor="w", padx=10)
        self._rpa_validar = ctk.CTkCheckBox(cfg, text="Validar 'Em Análise' no portal (só em Produção)")
        self._rpa_validar.pack(anchor="w", padx=10, pady=(8, 0))
        ctk.CTkLabel(cfg, text="Clica em Validar → Confirmar. Só CNPJ, nunca CPF. Validada, ela entra no banco como Ativa.",
                     text_color="gray60", anchor="w", justify="left", wraplength=420).pack(anchor="w", padx=10, pady=(0, 10))

        linha = ctk.CTkFrame(cfg, fg_color="transparent")
        linha.pack(anchor="w", padx=10, pady=4)
        ctk.CTkLabel(linha, text="Janela de horário:").pack(side="left")
        self._rpa_ini = ctk.CTkEntry(linha, width=70, placeholder_text="00:00")
        self._rpa_ini.pack(side="left", padx=6)
        ctk.CTkLabel(linha, text="até").pack(side="left")
        self._rpa_fim = ctk.CTkEntry(linha, width=70, placeholder_text="08:00")
        self._rpa_fim.pack(side="left", padx=6)
        linha = ctk.CTkFrame(cfg, fg_color="transparent")
        linha.pack(anchor="w", padx=10, pady=4)
        ctk.CTkLabel(linha, text="Intervalo entre execuções (min):").pack(side="left")
        self._rpa_intervalo = ctk.CTkEntry(linha, width=60)
        self._rpa_intervalo.pack(side="left", padx=6)
        ctk.CTkLabel(cfg, text="Início igual ao fim = o dia todo. Quando a janela fecha, a execução agendada para "
                               "entre um certificado e outro.", text_color="gray60", anchor="w", justify="left",
                     wraplength=420).pack(anchor="w", padx=10)

        ctk.CTkLabel(cfg, text="Fases", font=ctk.CTkFont(weight="bold")).pack(anchor="w", padx=10, pady=(10, 0))
        fases = ctk.CTkFrame(cfg, fg_color="transparent")
        fases.pack(anchor="w", padx=10)
        self._rpa_fases = {}
        for fase in FASES:
            cb = ctk.CTkCheckBox(fases, text=fase, width=105)
            cb.pack(side="left", pady=4)
            self._rpa_fases[fase] = cb

        ctk.CTkLabel(cfg, text="Certificados (nenhum marcado = todos)", font=ctk.CTkFont(weight="bold")).pack(
            anchor="w", padx=10, pady=(10, 0))
        self._rpa_certs_frame = ctk.CTkFrame(cfg, fg_color="transparent")
        self._rpa_certs_frame.pack(anchor="w", padx=10)
        self._rpa_certs = {}

        self._rpa_proteger = ctk.CTkCheckBox(cfg, text="Proteger serviços já gravados")
        self._rpa_proteger.pack(anchor="w", padx=10, pady=(10, 0))
        ctk.CTkLabel(cfg, text="Se a leitura de agora vier incompleta (ex.: PDF sem texto), não apaga os serviços "
                               "que já estão no banco.", text_color="gray60", anchor="w", justify="left",
                     wraplength=420).pack(anchor="w", padx=10, pady=(0, 4))
        self._rpa_apenas_novos = ctk.CTkCheckBox(cfg, text="Apenas insert em CNPJs novos")
        self._rpa_apenas_novos.pack(anchor="w", padx=10, pady=(10, 0))
        ctk.CTkLabel(cfg, text="Se o CNPJ já tem alguma linha no banco (neste certificado), não faz nada com ele: "
                               "só grava CNPJs que ainda não existem.", text_color="gray60", anchor="w",
                     justify="left", wraplength=420).pack(anchor="w", padx=10, pady=(0, 4))
        linha = ctk.CTkFrame(cfg, fg_color="transparent")
        linha.pack(anchor="w", padx=10, pady=4)
        ctk.CTkLabel(linha, text="Valor da coluna 'origem' no banco:").pack(side="left")
        self._rpa_origem = ctk.CTkEntry(linha, width=140)
        self._rpa_origem.pack(side="left", padx=6)
        botoes = ctk.CTkFrame(cfg, fg_color="transparent")
        botoes.pack(anchor="w", padx=10, pady=(12, 10))
        ctk.CTkButton(botoes, text="Salvar configuração", width=170, fg_color=COR_VERDE, hover_color="#24804a",
                      command=self._rpa_salvar).pack(side="left")
        ctk.CTkButton(botoes, text="Desfazer alterações", width=150, fg_color="gray40", hover_color="gray30",
                      command=lambda: self._rpa_preencher_config(forcar=True)).pack(side="left", padx=8)

        # Estado
        ctk.CTkLabel(est, text="Estado", font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=12, pady=(10, 4))
        self._rpa_estado = ctk.CTkLabel(est, text="Carregando...", justify="left", anchor="w", wraplength=380)
        self._rpa_estado.pack(fill="x", padx=12)
        self._rpa_infra = ctk.CTkLabel(est, text="", justify="left", anchor="w", wraplength=380, text_color="gray60")
        self._rpa_infra.pack(fill="x", padx=12, pady=(10, 0))
        acoes = ctk.CTkFrame(est, fg_color="transparent")
        acoes.pack(fill="x", padx=12, pady=(16, 4))
        self._rpa_reprocessar = ctk.CTkCheckBox(acoes, text="Reprocessar tudo (ignora o que já foi processado)")
        self._rpa_reprocessar.pack(anchor="w", pady=(0, 6))
        ctk.CTkButton(acoes, text="▶ Executar agora", width=150, fg_color=COR_AZUL,
                      command=self._rpa_executar).pack(side="left")
        ctk.CTkButton(acoes, text="■ Parar", width=100, fg_color=COR_VERMELHO, hover_color="#962d22",
                      command=self._rpa_parar).pack(side="left", padx=8)
        ctk.CTkLabel(est, justify="left", anchor="w", wraplength=380, text_color="gray60", text=(
            "Executar agora roda uma vez, na hora, com a configuração salva (ignora a janela e o liga/desliga). "
            "Parar encerra no próximo item.")).pack(fill="x", padx=12, pady=(6, 0))
        ctk.CTkButton(est, text="Limpar o que a simulação já processou", width=260, fg_color="gray40",
                      hover_color="gray30", command=lambda: self._rpa_limpar_cache("simulacao")).pack(
            anchor="w", padx=12, pady=(16, 4))

    def _rpa_montar_execucoes(self, f):
        barra = ctk.CTkFrame(f, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkLabel(barra, text="Duplo clique numa execução abre os eventos e os resultados dela.",
                     text_color="gray60").pack(side="left")
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self._rpa_carregar_execucoes).pack(side="right")
        self._rpa_tab_exec = self._tabela(f, [
            ("id", "Execução", 160), ("inicio", "Início", 120), ("duracao", "Duração", 70), ("origem", "Origem", 130),
            ("modo", "Modo", 90), ("status", "Status", 100), ("certs", "Certificados", 90),
            ("proc", "Processados", 90), ("cache", "Já em dia", 80), ("resultado", "Resultado", 300),
            ("erros", "Erros", 55), ("motivo", "Motivo", 220)])
        self._rpa_tab_exec.bind("<Double-1>", lambda _e: self._rpa_abrir_execucao())

    def _rpa_montar_eventos(self, f):
        barra = ctk.CTkFrame(f, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkLabel(barra, text="Execução:").pack(side="left")
        self._rpa_ev_exec = ctk.CTkComboBox(barra, width=200, values=["Todas"], command=lambda _v: self._rpa_render_eventos())
        self._rpa_ev_exec.set("Todas")
        self._rpa_ev_exec.pack(side="left", padx=6)
        ctk.CTkLabel(barra, text="Nível:").pack(side="left", padx=(10, 0))
        self._rpa_ev_nivel = ctk.CTkComboBox(barra, width=130, values=NIVEIS, command=lambda _v: self._rpa_render_eventos())
        self._rpa_ev_nivel.set("todos")
        self._rpa_ev_nivel.pack(side="left", padx=6)
        self._rpa_ev_busca = ctk.CTkEntry(barra, width=220, placeholder_text="Filtrar (CNPJ, nome, texto)")
        self._rpa_ev_busca.pack(side="left", padx=6)
        self._rpa_ev_busca.bind("<KeyRelease>", lambda _e: self._rpa_render_eventos())
        self._rpa_ev_seguir = ctk.CTkCheckBox(barra, text="Acompanhar ao vivo")
        self._rpa_ev_seguir.select()
        self._rpa_ev_seguir.pack(side="right")
        self._rpa_tab_ev = self._tabela(f, [
            ("hora", "Hora", 120), ("nivel", "Nível", 100), ("exec", "Execução", 170), ("cert", "Certificado", 130),
            ("fase", "Fase", 85), ("doc", "Documento", 140), ("mensagem", "O que aconteceu", 640)])
        self._rpa_tab_ev.bind("<Double-1>", lambda _e: self._rpa_detalhe_evento())

    def _rpa_montar_resultados(self, f):
        barra = ctk.CTkFrame(f, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkLabel(barra, text="Execução:").pack(side="left")
        self._rpa_res_exec = ctk.CTkComboBox(barra, width=200, values=[], command=lambda v: self._rpa_carregar_resultados(v))
        self._rpa_res_exec.pack(side="left", padx=6)
        self._rpa_res_info = ctk.CTkLabel(barra, text="", text_color="gray60")
        self._rpa_res_info.pack(side="left", padx=10)
        ctk.CTkButton(barra, text="↻", width=40, command=lambda: self._rpa_carregar_resultados(
            self._rpa_res_exec.get())).pack(side="right")
        self._rpa_btn_gravar = ctk.CTkButton(barra, text="Gravar selecionados no banco...", width=220,
                                             fg_color=COR_VERDE, hover_color="#24804a", state="disabled",
                                             command=self._rpa_gravar_selecionados)
        self._rpa_btn_gravar.pack(side="right", padx=6)
        self._rpa_tab_res = self._tabela(f, [
            ("cert", "Certificado", 120), ("fase", "Fase", 85), ("doc", "Documento", 140), ("nome", "Empresa", 230),
            ("validade", "Validade", 85), ("servicos", "Serviços", 170), ("data", "Data proc.", 90),
            ("acao", "Banco", 260), ("metodo", "Leitura", 90)])
        self._rpa_tab_res.bind("<<TreeviewSelect>>", lambda _e: self._rpa_detalhe_resultado())
        self._rpa_res_detalhe = ctk.CTkTextbox(f, height=150, font=ctk.CTkFont(family="Consolas", size=12))
        self._rpa_res_detalhe.pack(fill="x", pady=(6, 0))
        self._rpa_resultados = []

    # ── navegação / atualização ──────────────────────────────────────────────

    def _rpa_mostrar_sub(self, nome: str):
        self._rpa["sub"] = nome
        self._rpa_paginas[nome].tkraise()
        if nome == "Execuções":
            self._rpa_carregar_execucoes()
        elif nome == "Resultados" and not self._rpa_res_exec.get() and self._rpa["execucoes"]:
            self._rpa_carregar_resultados(self._rpa["execucoes"][0]["id"])
        elif nome == "Desfazer":
            self._rpa_carregar_diarios()
        elif nome == "Logs":
            self._rpa_tick(agendar=False)

    def _rpa_ao_entrar(self):
        self._rpa_tick(agendar=False)
        self._rpa_carregar_execucoes()

    def _rpa_tick(self, agendar: bool = True):
        if agendar:
            self.after(INTERVALO_MS, self._rpa_tick)
        if self.bloqueado or self._aba != "RPA Proc" or self._rpa["consultando"]:
            return
        self._rpa["consultando"] = True
        seq = self._rpa["seq"]

        log_seq = self._rpa["log_seq"]
        ver_logs = self._rpa["sub"] == "Logs"

        def trabalho():
            st = self.api._req("GET", "/rpa-proc/status", timeout=15)
            ev = self.api._req("GET", "/rpa-proc/eventos", params={"desde": seq, "limite": 2000}, timeout=15)
            lg = (self.api._req("GET", "/logs", params={"desde": log_seq, "limite": 3000}, timeout=15)
                  if ver_logs else None)
            return st, ev, lg

        def fim(res, erro):
            self._rpa["consultando"] = False
            if erro:
                self._rpa_estado.configure(text=f"Erro ao falar com a API: {erro}", text_color=COR_VERMELHO)
                return
            st, ev, lg = res
            if lg:
                self._rpa_receber_logs(lg)
            antes = self._rpa["status"]
            self._rpa["status"] = st
            self._rpa_render_status(st)
            if not self._rpa["cfg_carregada"]:
                self._rpa_preencher_config(forcar=True)
            if ev["eventos"]:
                self._rpa["eventos"] = (self._rpa["eventos"] + ev["eventos"])[-MAX_EVENTOS_TELA:]
                self._rpa["seq"] = ev["eventos"][-1]["seq"]
                self._rpa_render_eventos()
            rodando = st.get("rodando")
            mudou = bool(rodando) != bool(antes and antes.get("rodando"))
            if mudou or (rodando and time.time() - self._rpa["ultima_lista"] > 8):
                self._rpa_carregar_execucoes()
                if rodando and self._rpa_res_exec.get() == rodando["id"] and self._rpa["sub"] == "Resultados":
                    self._rpa_carregar_resultados(rodando["id"])
        self.em_thread(trabalho, fim)

    # ── painel ───────────────────────────────────────────────────────────────

    def _rpa_render_status(self, st: dict):
        cfg, ex = st["config"], st.get("rodando")
        modo = "PRODUÇÃO" if cfg["modo"] == "producao" else "SIMULAÇÃO"
        if cfg["ligado"]:
            self._rpa_pill.configure(text=f"  LIGADO · {modo}  ", fg_color=COR_VERDE if cfg["modo"] == "producao"
                                     else COR_AZUL)
        else:
            self._rpa_pill.configure(text=f"  DESLIGADO · {modo}  ", fg_color="gray40")
        if ex:
            a = ex.get("atual") or {}
            k = ex["contagem"]
            texto = (f"▶ RODANDO execução {ex['id']} ({ex['origem']}, {ex['modo']})\n"
                     f"Certificado: {a.get('certificado') or '—'}   Fase: {a.get('fase') or '—'}\n"
                     f"Item: {a.get('item') or '—'}\n"
                     f"Processados {k['processados']} · já em dia {k['pulados_cache']} · {_resumo_contagem(ex)} · "
                     f"erros {k['erros']}   ({_duracao(ex['inicio'], None)})")
            cor = COR_AZUL
        else:
            ult = st.get("ultima_execucao")
            texto = "Ocioso."
            if ult:
                texto += (f"\nÚltima: {ult['id']} — {ROTULO_STATUS.get(ult['status'], ult['status'])} em {_data(ult.get('fim'))} "
                          f"({ult['contagem']['processados']} processados · {_resumo_contagem(ult)} · "
                          f"{ult['contagem']['erros']} erros)")
            prox = st.get("proxima_execucao")
            texto += (f"\nPróxima execução agendada: {datetime.fromisoformat(prox):%d/%m %H:%M}" if prox
                      else "\nAgendamento desligado (use 'RPA ligado' ou 'Executar agora').")
            cor = ("gray10", "gray90")
        self._rpa_estado.configure(text=texto, text_color=cor)
        banco = {"postgres": "Postgres (DB_*)", "supabase_rest": "Supabase REST", "memoria": "memória (teste)"}.get(
            st.get("banco"), "NÃO configurado — só simulação sem comparar")
        self._rpa_infra.configure(text=(
            f"Banco: {banco}\nOCR (PDF escaneado): {st.get('ocr_versao') or 'indisponível'}\n"
            f"Janela {cfg['janela_inicio']}–{cfg['janela_fim']} ({'aberta' if st.get('janela_aberta') else 'fechada'} "
            f"agora) · intervalo {cfg['intervalo_min']} min\n{_texto_aplogs(st.get('aplogs'))}"))

    def _rpa_preencher_config(self, forcar: bool = False):
        st = self._rpa["status"]
        if not st or (self._rpa["cfg_carregada"] and not forcar):
            return
        cfg = st["config"]
        (self._rpa_ligado.select if cfg["ligado"] else self._rpa_ligado.deselect)()
        self._rpa_modo.set("Produção" if cfg["modo"] == "producao" else "Simulação")
        (self._rpa_validar.select if cfg["validar_em_analise"] else self._rpa_validar.deselect)()
        self._rpa_ao_mudar_modo(self._rpa_modo.get(), confirmar=False)
        for campo, valor in ((self._rpa_ini, cfg["janela_inicio"]), (self._rpa_fim, cfg["janela_fim"]),
                             (self._rpa_intervalo, str(cfg["intervalo_min"])), (self._rpa_origem, cfg.get("origem") or "")):
            campo.delete(0, "end")
            campo.insert(0, valor)
        for fase, cb in self._rpa_fases.items():
            (cb.select if fase in cfg["fases"] else cb.deselect)()
        if not self._rpa_certs:
            for i, c in enumerate(st["certificados"]):
                cb = ctk.CTkCheckBox(self._rpa_certs_frame, text=f"{c['id']}. {c['nome']}", width=200)
                cb.grid(row=i // 2, column=i % 2, sticky="w", pady=3)
                self._rpa_certs[c["id"]] = cb
        for cid, cb in self._rpa_certs.items():
            (cb.select if cid in cfg["certificados"] else cb.deselect)()
        (self._rpa_proteger.select if cfg.get("proteger_servicos", True) else self._rpa_proteger.deselect)()
        (self._rpa_apenas_novos.select if cfg.get("apenas_novos") else self._rpa_apenas_novos.deselect)()
        self._rpa["cfg_carregada"] = True

    def _rpa_ao_mudar_modo(self, valor: str, confirmar: bool = True):
        producao = valor == "Produção"
        if producao and confirmar and not messagebox.askyesno(
                "Modo Produção", "Em Produção o RPA GRAVA na tabela cnpj_certificados do banco.\n\n"
                                 "Confirmar a troca? (só vale depois de 'Salvar configuração')"):
            self._rpa_modo.set("Simulação")
            producao = False
        self._rpa_validar.configure(state="normal" if producao else "disabled")
        if not producao:
            self._rpa_validar.deselect()

    def _rpa_salvar(self):
        cfg = {
            "ligado": bool(self._rpa_ligado.get()),
            "modo": "producao" if self._rpa_modo.get() == "Produção" else "simulacao",
            "validar_em_analise": bool(self._rpa_validar.get()),
            "janela_inicio": self._rpa_ini.get().strip() or "00:00",
            "janela_fim": self._rpa_fim.get().strip() or "08:00",
            "intervalo_min": int(self._rpa_intervalo.get() or 60) if self._rpa_intervalo.get().strip().isdigit() else 60,
            "fases": [f for f, cb in self._rpa_fases.items() if cb.get()] or FASES,
            "certificados": [cid for cid, cb in self._rpa_certs.items() if cb.get()],
            "proteger_servicos": bool(self._rpa_proteger.get()),
            "apenas_novos": bool(self._rpa_apenas_novos.get()),
            "origem": self._rpa_origem.get().strip() or None,
            "usuario": self._usuario,
        }
        avisos = []
        if cfg["modo"] == "producao" and cfg["ligado"]:
            avisos.append("o RPA vai GRAVAR no banco sozinho, dentro da janela de horário")
        if cfg["validar_em_analise"]:
            avisos.append("vai clicar em VALIDAR no portal nas procurações 'Em Análise' (só CNPJ)")
        if avisos and not messagebox.askyesno("Confirmar configuração", "Atenção:\n- " + "\n- ".join(avisos) +
                                              "\n\nSalvar mesmo assim?"):
            return

        def fim(res, erro):
            if erro:
                return messagebox.showerror("RPA Proc", f"Configuração não salva: {erro}")
            self._rpa["status"] = {**(self._rpa["status"] or {}), "config": res["config"]}
            self._rpa_preencher_config(forcar=True)
            self.status("Configuração do RPA Proc salva.")
            self._rpa_tick(agendar=False)
        self.em_thread(lambda: self.api._req("PUT", "/rpa-proc/config", json=cfg, timeout=20), fim)

    def _rpa_executar(self):
        st = self._rpa["status"] or {}
        cfg = st.get("config") or {}
        reproc = bool(self._rpa_reprocessar.get())
        modo = "PRODUÇÃO (grava no banco)" if cfg.get("modo") == "producao" else "SIMULAÇÃO (não grava)"
        if not messagebox.askyesno("Executar agora", f"Executar o RPA Proc agora em {modo}"
                                   + (" reprocessando tudo" if reproc else "") + "?\n\n"
                                   "Usa a configuração SALVA (fases e certificados)."):
            return

        def fim(res, erro):
            if erro:
                return messagebox.showerror("RPA Proc", str(erro))
            self.status(f"Execução {res['execucao']['id']} iniciada — acompanhe em Eventos.")
            self._rpa_sub.set("Eventos")
            self._rpa_mostrar_sub("Eventos")
            self._rpa_ev_exec.set(res["execucao"]["id"])
            self._rpa_tick(agendar=False)
        self.em_thread(lambda: self.api._req("POST", "/rpa-proc/executar", json={
            "reprocessar": reproc, "usuario": self._usuario}, timeout=20), fim)

    def _rpa_parar(self):
        if not (self._rpa["status"] or {}).get("rodando"):
            return self.status("Nenhuma execução do RPA Proc rodando.")
        if not messagebox.askyesno("Parar", "Parar a execução atual do RPA Proc (no próximo item)?"):
            return
        self.em_thread(lambda: self.api._req("POST", "/rpa-proc/parar", params={"usuario": self._usuario}, timeout=15),
                       lambda _r, e: self.status(f"Erro: {e}" if e else "Parada pedida."))

    def _rpa_limpar_cache(self, modo: str):
        if not messagebox.askyesno("Limpar", f"Esquecer o que a {modo} já processou? A próxima execução nesse "
                                             f"modo processa todas as procurações de novo."):
            return
        self.em_thread(lambda: self.api._req("DELETE", "/rpa-proc/cache", params={"modo": modo}, timeout=15),
                       lambda r, e: self.status(f"Erro: {e}" if e else f"{r['removidos']} item(ns) esquecidos."))

    # ── execuções ────────────────────────────────────────────────────────────

    def _rpa_carregar_execucoes(self):
        self._rpa["ultima_lista"] = time.time()

        def fim(res, erro):
            if erro:
                return
            lista = res["execucoes"]
            self._rpa["execucoes"] = lista
            t = self._rpa_tab_exec
            sel = set(t.selection())
            t.delete(*t.get_children())
            for e in lista:
                k = e["contagem"]
                tag = {"concluida": "ok", "erro": "ruim", "interrompida": "aviso", "rodando": "rodando"}.get(e["status"], "neutro")
                t.insert("", "end", iid=e["id"], tags=(tag,), values=(
                    e["id"], _data(e["inicio"]), _duracao(e["inicio"], e.get("fim")), e["origem"],
                    "produção" if e["modo"] == "producao" else "simulação", ROTULO_STATUS.get(e["status"], e["status"]),
                    len(e["certificados"]),
                    k["processados"], k["pulados_cache"], _resumo_contagem(e), k["erros"], e.get("motivo") or ""))
            for iid in sel & set(t.get_children()):
                t.selection_add(iid)
            ids = [e["id"] for e in lista]
            self._rpa_ev_exec.configure(values=["Todas"] + ids)
            self._rpa_res_exec.configure(values=ids)
        self.em_thread(lambda: self.api._req("GET", "/rpa-proc/execucoes", params={"limite": 100}, timeout=15), fim)

    def _rpa_abrir_execucao(self):
        sel = self._rpa_tab_exec.selection()
        if not sel:
            return
        self._rpa_ev_exec.set(sel[0])
        self._rpa_carregar_resultados(sel[0])
        self._rpa_sub.set("Resultados")
        self._rpa_mostrar_sub("Resultados")
        # Os eventos dessa execução podem ser antigos: busca todos dela
        self.em_thread(lambda: self.api._req("GET", "/rpa-proc/eventos", params={"execucao": sel[0], "limite": 5000},
                                             timeout=30),
                       lambda r, e: None if e else self._rpa_juntar_eventos(r["eventos"]))

    def _rpa_juntar_eventos(self, eventos: list[dict]):
        vistos = {e["seq"] for e in self._rpa["eventos"]}
        novos = [e for e in eventos if e["seq"] not in vistos]
        if novos:
            self._rpa["eventos"] = sorted(self._rpa["eventos"] + novos, key=lambda e: e["seq"])[-MAX_EVENTOS_TELA:]
            self._rpa_render_eventos()

    # ── eventos ──────────────────────────────────────────────────────────────

    def _rpa_render_eventos(self):
        execucao = self._rpa_ev_exec.get()
        nivel = self._rpa_ev_nivel.get()
        busca = self._rpa_ev_busca.get().strip().lower()
        t = self._rpa_tab_ev
        t.delete(*t.get_children())
        for e in self._rpa["eventos"]:
            if execucao not in ("", "Todas") and e.get("execucao") != execucao:
                continue
            if nivel != "todos" and e["nivel"] != nivel:
                continue
            if busca and busca not in json.dumps(e, ensure_ascii=False).lower():
                continue
            tag = {"acao": "acao", "simulacao": "simulacao", "aviso": "aviso", "erro": "ruim"}.get(e["nivel"], "neutro")
            t.insert("", "end", iid=str(e["seq"]), tags=(tag,), values=(
                _data(e["ts"]), ROTULO_NIVEL.get(e["nivel"], e["nivel"]), e.get("execucao") or "",
                e.get("certificado") or "", e.get("fase") or "", e.get("documento") or "", e["mensagem"]))
        filhos = t.get_children()
        if filhos and self._rpa_ev_seguir.get():
            t.see(filhos[-1])

    def _rpa_detalhe_evento(self):
        sel = self._rpa_tab_ev.selection()
        if not sel:
            return
        e = next((x for x in self._rpa["eventos"] if str(x["seq"]) == sel[0]), None)
        if e:
            messagebox.showinfo("Evento", json.dumps(e, ensure_ascii=False, indent=1)[:3000])

    # ── resultados ───────────────────────────────────────────────────────────

    def _rpa_carregar_resultados(self, exec_id: str):
        if not exec_id:
            return
        self._rpa_res_exec.set(exec_id)

        def fim(res, erro):
            if erro:
                self._rpa_res_info.configure(text=f"Erro: {erro}")
                return
            lista = res["resultados"]
            self._rpa_resultados = lista
            t = self._rpa_tab_res
            t.delete(*t.get_children())
            for i, r in enumerate(lista):
                linha = r.get("linha") or {}
                serv = ("Todos os serviços" if linha.get("todos_servicos") else
                        r["situacao_servicos"] if r["situacao_servicos"].strip() in
                        ("Extração incompleta", "Extração parcial via texto") else
                        f"{len(linha.get('servicos') or [])} serviço(s) · faltam {len(linha.get('servicos_faltantes') or [])}")
                if r.get("texto_banco"):
                    acao = ("" if r["modo"] == "producao" or r["acao"] in ("lida", "nao_grava", "nao_existe")
                            else "SIMULAÇÃO: ") + r["texto_banco"]
                elif r.get("sem_mudanca"):
                    acao = "igual ao banco (nada gravado)"
                elif r["modo"] == "producao":
                    acao = ("GRAVADO" if r["gravado"] else f"FALHOU: {r.get('erro')}") + \
                           {"inserir": " (linha nova)", "atualizar": f" (mudou {', '.join(r['diferencas'])})",
                            "igual": " (já estava igual)"}.get(r["acao"], "")
                else:
                    acao = {"inserir": "inseriria (linha nova)", "atualizar": f"atualizaria {', '.join(r['diferencas'])}",
                            "igual": "igual ao banco", "sem_banco": "gravaria (sem banco p/ comparar)"}.get(
                        r["acao"], r["acao"])
                if r.get("protegido"):
                    acao += " · serviços preservados"
                aplicado = r.get("aplicado") or {}
                if aplicado.get("ok"):
                    acao = f"✓ GRAVADO à mão por {aplicado.get('por') or '?'} ({_data(aplicado.get('ts'))}) · " + acao
                tag = ("ruim" if r.get("erro") else "ok" if r["acao"] == "igual" or r.get("gravado")
                       else "aviso" if r["acao"] == "atualizar" else "simulacao")
                t.insert("", "end", iid=str(i), tags=(tag,), values=(
                    r["certificado"], r["fase"], r["documento"], r["nome"], r["validade"], serv,
                    r.get("data_procuracao") or "", acao, r.get("metodo") or ""))
            acoes = {}
            for r in lista:
                acoes[r["acao"]] = acoes.get(r["acao"], 0) + 1
            self._rpa_res_info.configure(text=f"{len(lista)} procuração(ões) · " +
                                         " · ".join(f"{k}: {v}" for k, v in sorted(acoes.items())))
            simulacao = bool(lista) and all(r.get("modo") == "simulacao" for r in lista)
            self._rpa_btn_gravar.configure(state="normal" if simulacao else "disabled",
                                           fg_color=COR_VERDE if simulacao else ("gray70", "gray30"))
        self.em_thread(lambda: self.api._req("GET", f"/rpa-proc/execucoes/{exec_id}/resultados", timeout=30), fim)

    def _rpa_detalhe_resultado(self):
        sel = self._rpa_tab_res.selection()
        if not sel:
            return
        r = self._rpa_resultados[int(sel[0])]
        texto = (f"Diferenças para o banco: {json.dumps(r.get('diferencas') or {}, ensure_ascii=False)}\n"
                 f"Dados do cancelamento: {r.get('dados_cancelamento') or '—'}\n"
                 f"Linha {'gravada' if r.get('gravado') else 'que seria gravada'} em cnpj_certificados:\n"
                 + json.dumps(r.get("linha"), ensure_ascii=False, indent=1))
        self._rpa_res_detalhe.delete("1.0", "end")
        self._rpa_res_detalhe.insert("1.0", texto)

    # ── simulação → banco ("ok, então faça isso") ────────────────────────────

    def _rpa_gravar_selecionados(self):
        exec_id = self._rpa_res_exec.get()
        itens = [self._rpa_resultados[int(i)]["idx"] for i in self._rpa_tab_res.selection()]
        if not itens:
            return messagebox.showinfo("Gravar no banco", "Selecione na tabela os itens da simulação que quer gravar "
                                       "(Ctrl ou Shift para vários).")
        self.status(f"Conferindo {len(itens)} item(ns) com o banco (prévia, nada é gravado)...")
        caminho = f"/rpa-proc/execucoes/{exec_id}/gravar"

        def fim(res, erro):
            if erro:
                self.status(f"Erro na prévia: {erro}")
                return messagebox.showerror("Gravar no banco", str(erro))
            self.status("Prévia pronta: confira e confirme.")
            DialogPreviaGravar(self, exec_id, res, lambda forcar: self._rpa_confirmar_gravar(caminho, itens, forcar, exec_id))
        self.em_thread(lambda: self.api._req("POST", caminho, json={"itens": itens}, timeout=120), fim)

    def _rpa_confirmar_gravar(self, caminho: str, itens: list[int], forcar: bool, exec_id: str):
        self.status(f"Gravando no banco ({len(itens)} item(ns) escolhido(s))...")

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao gravar: {erro}")
                return messagebox.showerror("Gravar no banco", str(erro))
            k = res["contagem"]
            msg = (f"Gravado(s): {k.get('gravado', 0)}"
                   + (f"\nPulado(s) por conflito: {k['conflito']}" if k.get("conflito") else "")
                   + (f"\nJá gravado(s) antes: {k['ja_gravado']}" if k.get("ja_gravado") else "")
                   + (f"\nIgual(is) ao banco (nada a fazer): {k['igual']}" if k.get("igual") else "")
                   + (f"\nCom erro: {k['erro']}" if k.get("erro") else ""))
            if res.get("diario"):
                msg += f"\n\nPara voltar atrás: sub-aba Desfazer, diário {res['diario']}."
            self.status(msg.replace("\n", " · "))
            messagebox.showinfo("Gravar no banco", msg)
            self._rpa_carregar_resultados(exec_id)
        self.em_thread(lambda: self.api._req("POST", caminho, timeout=300, json={
            "itens": itens, "confirmar": True, "forcar": forcar, "usuario": f"{self._usuario} (app)"}), fim)

    # ── desfazer ─────────────────────────────────────────────────────────────

    def _rpa_montar_desfazer(self, f):
        barra = ctk.CTkFrame(f, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkLabel(barra, text="Toda gravação no banco fica aqui: como a linha era antes e como ficou. "
                                 "Escolha um diário para ver e desfazer.", text_color="gray60").pack(side="left")
        ctk.CTkButton(barra, text="↻ Atualizar", width=100, command=self._rpa_carregar_diarios).pack(side="right")
        self._rpa_tab_diarios = self._tabela(f, [
            ("id", "Diário", 190), ("tipo", "O quê", 190), ("criado", "Quando", 120), ("por", "Quem", 160),
            ("grav", "Gravações", 80), ("ins", "Inseridas", 75), ("atu", "Atualizadas", 85),
            ("desf", "Desfeitas", 75), ("falhas", "Falhas", 60)])
        self._rpa_tab_diarios.configure(height=6, selectmode="browse")
        self._rpa_tab_diarios.bind("<<TreeviewSelect>>", lambda _e: self._rpa_carregar_entradas())
        acoes = ctk.CTkFrame(f, fg_color="transparent")
        acoes.pack(fill="x", pady=(8, 0))
        self._rpa_desf_info = ctk.CTkLabel(acoes, text="", text_color="gray60")
        self._rpa_desf_info.pack(side="left")
        ctk.CTkButton(acoes, text="Salvar SQL de desfazer...", width=180, fg_color="gray40", hover_color="gray30",
                      command=self._rpa_salvar_sql).pack(side="right")
        ctk.CTkButton(acoes, text="Desfazer tudo...", width=140, fg_color=COR_VERMELHO, hover_color="#922b21",
                      command=lambda: self._rpa_desfazer(todas=True)).pack(side="right", padx=6)
        ctk.CTkButton(acoes, text="Desfazer selecionadas...", width=170, fg_color=COR_LARANJA, hover_color="#a8650a",
                      command=lambda: self._rpa_desfazer(todas=False)).pack(side="right")
        ctk.CTkButton(acoes, text="Desfazer só a marcação (sem mudança)...", width=260, fg_color="gray40",
                      hover_color="gray30", command=lambda: self._rpa_desfazer(todas=True, so_sem_mudanca=True)
                      ).pack(side="right", padx=6)
        self._rpa_tab_entradas = self._tabela(f, [
            ("n", "#", 45), ("acao", "O que fez", 120), ("doc", "Documento", 140), ("nome", "Empresa", 230),
            ("sessao", "Certificado (sessão)", 150), ("validade", "Validade", 85), ("campos", "Campos que mudaram", 260),
            ("desfeita", "Desfeita?", 200)])
        self._rpa_tab_entradas.bind("<<TreeviewSelect>>", lambda _e: self._rpa_detalhe_entrada())
        self._rpa_desf_detalhe = ctk.CTkTextbox(f, height=150, font=ctk.CTkFont(family="Consolas", size=12))
        self._rpa_desf_detalhe.pack(fill="x", pady=(6, 0))
        self._rpa_entradas = []

    def _rpa_carregar_diarios(self):
        def fim(res, erro):
            if erro:
                return self._rpa_desf_info.configure(text=f"Erro: {erro}")
            t = self._rpa_tab_diarios
            sel = t.selection()
            t.delete(*t.get_children())
            for d in res["diarios"]:
                tipo = ("execução em produção" if d["tipo"] == "execucao"
                        else f"gravado à mão (simulação {d.get('simulacao') or '?'})")
                tag = "neutro" if not d["pendentes_desfazer"] else ("aviso" if d["desfeitas"] else "acao")
                t.insert("", "end", iid=d["id"], tags=(tag,), values=(
                    d["id"], tipo, _data(d["criado_em"]), d.get("por") or "", d["gravacoes"], d["inseridas"],
                    d["atualizadas"], d["desfeitas"], d["falhas"]))
            if sel and t.exists(sel[0]):
                t.selection_set(sel[0])
            self._rpa_desf_info.configure(text=f"{len(res['diarios'])} diário(s)")
        self.em_thread(lambda: self.api._req("GET", "/rpa-proc/desfazer", timeout=30), fim)

    def _rpa_diario_atual(self) -> str | None:
        sel = self._rpa_tab_diarios.selection()
        return sel[0] if sel else None

    def _rpa_carregar_entradas(self):
        diario_id = self._rpa_diario_atual()
        if not diario_id:
            return

        def fim(res, erro):
            if erro:
                return self._rpa_desf_info.configure(text=f"Erro: {erro}")
            self._rpa_entradas = res["entradas"]
            t = self._rpa_tab_entradas
            t.delete(*t.get_children())
            for e in res["entradas"]:
                ch = e["chave"]
                desf = e.get("desfeito") or {}
                if desf.get("resultado") == "ok":
                    texto_desf, tag = f"✓ desfeita por {desf.get('por') or '?'} ({_data(desf.get('ts'))})", "neutro"
                elif desf:
                    texto_desf, tag = f"tentativa: {desf.get('resultado')}", "aviso"
                elif e["gravado"] is False:
                    texto_desf, tag = f"não gravou: {e.get('erro')}", "ruim"
                else:
                    texto_desf, tag = "", "acao"
                acao = {"inseriu": "inseriu (nova)", "atualizou": "atualizou", "status": "status → Ativa"}[e["acao"]]
                t.insert("", "end", iid=str(e["n"]), tags=(tag,), values=(
                    e["n"], acao, e.get("documento") or ch["cnpj"], e.get("nome") or "", ch["certificado_sessao"],
                    ch["validade"], ", ".join(e.get("campos") or []), texto_desf))
            d = res["diario"]
            self._rpa_desf_info.configure(text=f"{d['id']}: {d['gravacoes']} gravação(ões), {d['desfeitas']} desfeita(s)")
        self.em_thread(lambda: self.api._req("GET", f"/rpa-proc/desfazer/{diario_id}", timeout=30), fim)

    def _rpa_detalhe_entrada(self):
        sel = self._rpa_tab_entradas.selection()
        if not sel:
            return
        e = next((x for x in self._rpa_entradas if str(x["n"]) == sel[0]), None)
        if not e:
            return
        campos = e.get("campos") or []
        if e["antes"] is None:
            texto = "A linha NÃO EXISTIA: desfazer apaga a linha.\n\nComo ficou:\n" + json.dumps(
                e.get("depois") or e.get("enviado"), ensure_ascii=False, indent=1)
        else:
            depois = e.get("depois") or e.get("enviado") or {}
            texto = "Campo: como era  →  como ficou\n" + "\n".join(
                f"  {c}: {json.dumps(e['antes'].get(c), ensure_ascii=False)}  →  {json.dumps(depois.get(c), ensure_ascii=False)}"
                for c in campos) + "\n\nLinha completa como era (desfazer volta a isto):\n" + json.dumps(
                e["antes"], ensure_ascii=False, indent=1)
        self._rpa_desf_detalhe.delete("1.0", "end")
        self._rpa_desf_detalhe.insert("1.0", texto)

    def _rpa_desfazer(self, todas: bool, so_sem_mudanca: bool = False):
        diario_id = self._rpa_diario_atual()
        if not diario_id:
            return messagebox.showinfo("Desfazer", "Escolha um diário na tabela de cima.")
        itens = None if todas else [int(i) for i in self._rpa_tab_entradas.selection()]
        if not todas and not itens:
            return messagebox.showinfo("Desfazer", "Selecione as gravações que quer desfazer (Ctrl ou Shift para várias).")
        caminho = f"/rpa-proc/desfazer/{diario_id}"
        self.status("Conferindo com o banco (prévia, nada muda)...")

        def fim(res, erro):
            if erro:
                self.status(f"Erro na prévia: {erro}")
                return messagebox.showerror("Desfazer", str(erro))
            self.status("Prévia pronta: confira e confirme.")
            DialogPreviaDesfazer(self, diario_id, res,
                                 lambda: self._rpa_confirmar_desfazer(caminho, itens, diario_id, so_sem_mudanca))
        self.em_thread(lambda: self.api._req("POST", caminho, json={"itens": itens, "so_sem_mudanca": so_sem_mudanca},
                                             timeout=120), fim)

    def _rpa_confirmar_desfazer(self, caminho: str, itens, diario_id: str, so_sem_mudanca: bool = False):
        self.status(f"Desfazendo {diario_id}...")

        def fim(res, erro):
            if erro:
                self.status(f"Erro ao desfazer: {erro}")
                return messagebox.showerror("Desfazer", str(erro))
            k = res["contagem"]
            msg = (f"Desfeita(s): {k.get('ok', 0)}"
                   + (f"\nEm conflito (a linha mudou depois, não mexeu): {k['conflito']}" if k.get("conflito") else "")
                   + (f"\nNão existe(m) mais no banco: {k['sumiu']}" if k.get("sumiu") else "")
                   + (f"\nNão tinha(m) chegado ao banco: {k['nao_gravou']}" if k.get("nao_gravou") else ""))
            self.status(msg.replace("\n", " · "))
            messagebox.showinfo("Desfazer", msg)
            self._rpa_carregar_diarios()
            self._rpa_carregar_entradas()
        self.em_thread(lambda: self.api._req("POST", caminho, timeout=300, json={
            "itens": itens, "confirmar": True, "so_sem_mudanca": so_sem_mudanca,
            "usuario": f"{self._usuario} (app)"}), fim)

    def _rpa_salvar_sql(self):
        diario_id = self._rpa_diario_atual()
        if not diario_id:
            return messagebox.showinfo("SQL de desfazer", "Escolha um diário na tabela de cima.")
        destino = filedialog.asksaveasfilename(title="Salvar SQL de desfazer", defaultextension=".sql",
                                               initialfile=f"desfazer_{diario_id}.sql",
                                               filetypes=[("SQL", "*.sql"), ("Todos", "*.*")])
        if not destino:
            return

        def fim(dados, erro):
            if erro:
                return messagebox.showerror("SQL de desfazer", str(erro))
            with open(destino, "wb") as arq:
                arq.write(dados)
            self.status(f"SQL de desfazer salvo em {destino}. Dá para rodar no SQL Editor do Supabase.")
        self.em_thread(lambda: self.api.baixar(f"/rpa-proc/desfazer/{diario_id}/sql"), fim)

    # ── logs (técnico: tudo que roda na API) ─────────────────────────────────

    def _rpa_montar_logs(self, f):
        barra = ctk.CTkFrame(f, fg_color="transparent")
        barra.pack(fill="x")
        ctk.CTkLabel(barra, text="Nível:").pack(side="left")
        self._log_nivel = ctk.CTkComboBox(barra, width=150, values=list(NIVEIS_LOG),
                                          command=lambda _v: self._rpa_render_logs())
        self._log_nivel.set("tudo (debug)")
        self._log_nivel.pack(side="left", padx=6)
        ctk.CTkLabel(barra, text="Módulo:").pack(side="left", padx=(8, 0))
        self._log_modulo = ctk.CTkComboBox(barra, width=130, values=["todos"], command=lambda _v: self._rpa_render_logs())
        self._log_modulo.set("todos")
        self._log_modulo.pack(side="left", padx=6)
        self._log_busca = ctk.CTkEntry(barra, width=220, placeholder_text="Filtrar (CNPJ, execução, texto)")
        self._log_busca.pack(side="left", padx=6)
        self._log_busca.bind("<KeyRelease>", lambda _e: self._rpa_render_logs())
        self._log_seguir = ctk.CTkCheckBox(barra, text="Acompanhar ao vivo")
        self._log_seguir.select()
        self._log_seguir.pack(side="right")
        acoes = ctk.CTkFrame(f, fg_color="transparent")
        acoes.pack(fill="x", pady=(6, 0))
        self._log_btn_print = ctk.CTkButton(acoes, text="🖼 Ver print do erro", width=150, state="disabled",
                                            command=self._rpa_ver_print)
        self._log_btn_print.pack(side="left")
        ctk.CTkButton(acoes, text="Detalhe", width=90, command=self._rpa_detalhe_log).pack(side="left", padx=6)
        ctk.CTkButton(acoes, text="Copiar selecionados", width=150, fg_color="gray40", hover_color="gray30",
                      command=self._rpa_copiar_logs).pack(side="left")
        ctk.CTkButton(acoes, text="Limpar tela", width=100, fg_color="gray40", hover_color="gray30",
                      command=self._rpa_limpar_logs).pack(side="left", padx=6)
        self._log_info = ctk.CTkLabel(acoes, text="", text_color="gray60")
        self._log_info.pack(side="right")
        self._rpa_tab_log = self._tabela(f, [
            ("hora", "Hora", 120), ("nivel", "Nível", 80), ("modulo", "Módulo", 90), ("mensagem", "Mensagem", 900)])
        self._rpa_tab_log.bind("<Double-1>", lambda _e: self._rpa_detalhe_log())
        self._rpa_tab_log.bind("<<TreeviewSelect>>", lambda _e: self._rpa_log_selecionado())

    def _rpa_receber_logs(self, lg: dict):
        if lg.get("modulos") and lg["modulos"] != self._rpa["log_modulos"]:
            self._rpa["log_modulos"] = lg["modulos"]
            self._log_modulo.configure(values=["todos"] + lg["modulos"])
        if lg["logs"]:
            self._rpa["logs"] = (self._rpa["logs"] + lg["logs"])[-MAX_LOGS_TELA:]
            self._rpa["log_seq"] = lg["logs"][-1]["seq"]
            self._rpa_render_logs()
        elif lg.get("ultimo", 0) < self._rpa["log_seq"]:     # a API reiniciou: recomeça a contagem
            self._rpa["log_seq"] = 0

    def _rpa_render_logs(self):
        minimo = ORDEM_LOG[NIVEIS_LOG.get(self._log_nivel.get(), "DEBUG")]
        modulo = self._log_modulo.get()
        busca = self._log_busca.get().strip().lower()
        t = self._rpa_tab_log
        t.delete(*t.get_children())
        n = 0
        for r in self._rpa["logs"]:
            if ORDEM_LOG.get(r["nivel"], 0) < minimo or (modulo not in ("", "todos") and r["modulo"] != modulo):
                continue
            if busca and busca not in (r["mensagem"] + (r.get("exc") or "")).lower():
                continue
            marca = ("📎 " if r.get("anexo") else "") + ("⚠ " if r.get("exc") else "")
            tag = {"ERROR": "ruim", "CRITICAL": "ruim", "WARNING": "aviso", "DEBUG": "neutro"}.get(r["nivel"], "")
            t.insert("", "end", iid=str(r["seq"]), tags=(tag,) if tag else (), values=(
                _data(r["ts"]), r["nivel"], r["modulo"], marca + r["mensagem"].replace("\n", " ⏎ ")))
            n += 1
        self._log_info.configure(text=f"{n} de {len(self._rpa['logs'])} linhas")
        filhos = t.get_children()
        if filhos and self._log_seguir.get():
            t.see(filhos[-1])

    def _rpa_log(self, iid: str | None = None) -> dict | None:
        sel = [iid] if iid else list(self._rpa_tab_log.selection())
        if not sel:
            return None
        return next((r for r in self._rpa["logs"] if str(r["seq"]) == sel[0]), None)

    def _rpa_log_selecionado(self):
        r = self._rpa_log()
        self._log_btn_print.configure(state="normal" if r and r.get("anexo") else "disabled")

    def _rpa_detalhe_log(self):
        r = self._rpa_log()
        if not r:
            return
        janela = ctk.CTkToplevel(self)
        janela.title(f"Log {r['seq']} — {r['nivel']} — {r['modulo']}")
        janela.geometry("900x520")
        janela.transient(self)
        caixa = ctk.CTkTextbox(janela, font=ctk.CTkFont(family="Consolas", size=12), wrap="word")
        caixa.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        caixa.insert("1.0", f"{_data(r['ts'])}  {r['nivel']}  {r['logger']}\n\n{r['mensagem']}"
                     + (f"\n\n── Erro completo ──\n{r['exc']}" if r.get("exc") else "")
                     + (f"\n\nAnexo: {r['anexo']}" if r.get("anexo") else ""))
        botoes = ctk.CTkFrame(janela, fg_color="transparent")
        botoes.pack(fill="x", padx=10, pady=(0, 10))
        if r.get("anexo"):
            ctk.CTkButton(botoes, text="🖼 Ver print", width=120, command=lambda: self._rpa_ver_print(r)).pack(side="left")
            ctk.CTkButton(botoes, text="Salvar HTML da página...", width=180, fg_color="gray40", hover_color="gray30",
                          command=lambda: self._rpa_salvar_html(r)).pack(side="left", padx=6)
        ctk.CTkButton(botoes, text="Copiar", width=90, fg_color="gray40", hover_color="gray30",
                      command=lambda: (self.clipboard_clear(), self.clipboard_append(caixa.get("1.0", "end")))).pack(side="right")

    def _rpa_ver_print(self, r: dict | None = None):
        r = r or self._rpa_log()
        if not r or not r.get("anexo"):
            return

        def mostrar(dados, erro):
            if erro:
                return messagebox.showerror("Print", str(erro))
            try:
                from PIL import Image, ImageTk  # noqa: F401  (o CTkImage precisa dos dois)
                img = Image.open(io.BytesIO(dados))
            except Exception:
                return self._rpa_abrir_no_sistema(dados, r["anexo"].split("/")[-1])
            larg = min(img.width, 1200)
            alt = int(img.height * larg / img.width)
            janela = ctk.CTkToplevel(self)
            janela.title(f"Print — {r['anexo']}")
            janela.geometry(f"{larg + 40}x{min(alt, 800) + 60}")
            janela.transient(self)
            area = ctk.CTkScrollableFrame(janela)
            area.pack(fill="both", expand=True, padx=8, pady=8)
            imagem = ctk.CTkImage(light_image=img, dark_image=img, size=(larg, alt))
            ctk.CTkLabel(area, image=imagem, text="").pack()
            janela._imagem = imagem      # mantém a referência viva
        self.em_thread(lambda: self.api.baixar(f"/rpa-proc/anexos/{r['anexo']}"), mostrar)

    def _rpa_abrir_no_sistema(self, dados: bytes, nome: str):
        """Sem Pillow/ImageTk: salva o print numa pasta temporária e abre no visualizador do sistema."""
        import os
        import subprocess
        import sys
        import tempfile
        caminho = os.path.join(tempfile.gettempdir(), nome)
        with open(caminho, "wb") as arq:
            arq.write(dados)
        try:
            if sys.platform.startswith("win"):
                os.startfile(caminho)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", caminho])
            self.status(f"Print aberto no visualizador do sistema: {caminho}")
        except Exception as e:
            messagebox.showinfo("Print", f"Print salvo em {caminho} ({e})")

    def _rpa_salvar_html(self, r: dict):
        destino = filedialog.asksaveasfilename(defaultextension=".html", initialfile=r["anexo"].split("/")[-1]
                                               .replace(".png", ".html"), filetypes=[("HTML", "*.html")])
        if not destino:
            return

        def fim(dados, erro):
            if erro:
                return messagebox.showerror("HTML", str(erro))
            with open(destino, "wb") as arq:
                arq.write(dados)
            self.status(f"HTML salvo em {destino}")
        self.em_thread(lambda: self.api.baixar(f"/rpa-proc/anexos/{r['anexo'].replace('.png', '.html')}"), fim)

    def _rpa_copiar_logs(self):
        sel = self._rpa_tab_log.selection()
        linhas = []
        for iid in sel:
            r = self._rpa_log(iid)
            if r:
                linhas.append(f"{_data(r['ts'])} {r['nivel']} {r['modulo']} {r['mensagem']}"
                              + (f"\n{r['exc']}" if r.get("exc") else ""))
        if linhas:
            self.clipboard_clear()
            self.clipboard_append("\n".join(linhas))
            self.status(f"{len(linhas)} linha(s) de log copiada(s).")

    def _rpa_limpar_logs(self):
        self._rpa["logs"] = []
        self._rpa_render_logs()



# ── Diálogos de prévia ────────────────────────────────────────────────────────

_ROTULO_GRAVAR = {"nao_existe": "não existe no banco: não insere", "gravar": "VAI GRAVAR", "conflito": "CONFLITO (mudou no banco)", "igual": "igual ao banco: nada a fazer",
                  "ja_gravado": "já gravado antes", "sem_linha": "sem linha", "invalido": "item inválido",
                  "erro": "erro", "gravado": "gravado"}
_ROTULO_DESFAZER = {"restaurar": "VAI VOLTAR ao que era", "apagar": "VAI APAGAR (foi inserida)",
                    "conflito": "CONFLITO: mudou depois, não mexe", "sumiu": "não existe mais: nada a fazer",
                    "nao_gravou": "não tinha chegado ao banco"}


def _janela(pai, titulo: str, largura: int = 1100, altura: int = 560):
    j = ctk.CTkToplevel(pai)
    j.title(titulo)
    j.geometry(f"{largura}x{altura}")
    j.transient(pai)
    j.after(100, j.grab_set)
    return j


def DialogPreviaGravar(app, exec_id: str, previa: dict, ao_confirmar):
    """Prévia do "gravar selecionados": o que vai mudar AGORA em cada item, com os conflitos."""
    j = _janela(app, f"Gravar no banco — simulação {exec_id}")
    itens = previa["itens"]
    k = previa["contagem"]
    ctk.CTkLabel(j, anchor="w", justify="left", wraplength=1050, text=(
        f"Prévia (nada foi gravado ainda): {k.get('gravar', 0)} item(ns) vão ser gravados em cnpj_certificados"
        + (f", {k['conflito']} em conflito" if k.get("conflito") else "")
        + (f", {k['igual']} já iguais ao banco" if k.get("igual") else "")
        + (f", {k['ja_gravado']} já gravados antes" if k.get("ja_gravado") else "")
        + ". Conflito = a linha mudou no banco depois da simulação (ex.: o RPA antigo gravou). "
          "Tudo o que for gravado entra num diário de desfazer.")).pack(fill="x", padx=14, pady=(12, 4))
    tabela = app._tabela(j, [("doc", "Documento", 140), ("nome", "Empresa", 230), ("fase", "Fase", 85),
                             ("validade", "Validade", 85), ("o_que", "No banco agora", 260),
                             ("resultado", "Resultado", 200)])
    for i, it in enumerate(itens):
        if it.get("acao") == "inserir":
            o_que = "insere linha nova"
        elif it.get("acao") == "atualizar":
            o_que = "atualiza " + ", ".join(it.get("diferencas") or {})
        else:
            o_que = it.get("motivo") or it.get("acao") or ""
        if it.get("conflito"):
            o_que += f" · {it['conflito']}"
        tag = {"gravar": "simulacao", "conflito": "ruim", "igual": "neutro", "ja_gravado": "neutro"}.get(it["resultado"], "aviso")
        tabela.insert("", "end", iid=str(i), tags=(tag,), values=(
            it.get("documento"), it.get("nome"), it.get("fase"), it.get("validade"), o_que,
            _ROTULO_GRAVAR.get(it["resultado"], it["resultado"])))
    detalhe = ctk.CTkTextbox(j, height=120, font=ctk.CTkFont(family="Consolas", size=12))
    detalhe.pack(fill="x", padx=14, pady=(6, 0))

    def ver(_e=None):
        sel = tabela.selection()
        if sel:
            it = itens[int(sel[0])]
            detalhe.delete("1.0", "end")
            detalhe.insert("1.0", "Campo: no banco agora  →  vai ficar\n" + "\n".join(
                f"  {c}: {json.dumps(v[0], ensure_ascii=False)}  →  {json.dumps(v[1], ensure_ascii=False)}"
                for c, v in (it.get("diferencas") or {}).items()) + (f"\n\nAviso: {it['aviso']}" if it.get("aviso") else ""))
    tabela.bind("<<TreeviewSelect>>", ver)
    rodape = ctk.CTkFrame(j, fg_color="transparent")
    rodape.pack(fill="x", padx=14, pady=10)
    forcar = ctk.CTkCheckBox(rodape, text="Gravar também os itens em CONFLITO (passa por cima do que mudou no banco)")
    if k.get("conflito"):
        forcar.pack(side="left")
    total = k.get("gravar", 0)

    def confirmar():
        n = total + (k.get("conflito", 0) if forcar.get() else 0)
        if not n:
            return messagebox.showinfo("Gravar no banco", "Nada a gravar.", parent=j)
        if messagebox.askyesno("Gravar no banco", f"Gravar {n} item(ns) em cnpj_certificados agora?", parent=j):
            j.destroy()
            ao_confirmar(bool(forcar.get()))
    ctk.CTkButton(rodape, text="Cancelar", width=100, fg_color="gray40", hover_color="gray30",
                  command=j.destroy).pack(side="right")
    ctk.CTkButton(rodape, text="Gravar no banco", width=160, fg_color=COR_VERDE, hover_color="#24804a",
                  command=confirmar).pack(side="right", padx=8)


def DialogPreviaDesfazer(app, diario_id: str, previa: dict, ao_confirmar):
    """Prévia do desfazer: o que volta, o que é apagado e o que fica (conflito)."""
    j = _janela(app, f"Desfazer — {diario_id}")
    itens = previa["itens"]
    k = previa["contagem"]
    n = k.get("restaurar", 0) + k.get("apagar", 0)
    ctk.CTkLabel(j, anchor="w", justify="left", wraplength=1050, text=(
        f"Prévia (nada mudou ainda): {k.get('restaurar', 0)} linha(s) voltam ao que eram, {k.get('apagar', 0)} são "
        f"apagadas (tinham sido inseridas)" + (f", {k['conflito']} em CONFLITO (mudaram depois do aplogin: "
                                               f"ficam como estão)" if k.get("conflito") else "")
        + (f", {k['sumiu']} não existem mais" if k.get("sumiu") else "") + ".")).pack(fill="x", padx=14, pady=(12, 4))
    tabela = app._tabela(j, [("n", "#", 45), ("doc", "Documento", 140), ("nome", "Empresa", 230),
                             ("sessao", "Certificado (sessão)", 150), ("validade", "Validade", 85),
                             ("feito", "O que o aplogin fez", 120), ("resultado", "Desfazer", 240)])
    for it in itens:
        tag = {"restaurar": "aviso", "apagar": "ruim", "conflito": "neutro"}.get(it["resultado"], "neutro")
        tabela.insert("", "end", tags=(tag,), values=(
            it["n"], it.get("documento") or it["chave"]["cnpj"], it.get("nome") or "", it["chave"]["certificado_sessao"],
            it["chave"]["validade"], it["acao_original"], _ROTULO_DESFAZER.get(it["resultado"], it["resultado"])))
    rodape = ctk.CTkFrame(j, fg_color="transparent")
    rodape.pack(fill="x", padx=14, pady=10)

    def confirmar():
        if not n:
            return messagebox.showinfo("Desfazer", "Nada a desfazer.", parent=j)
        if messagebox.askyesno("Desfazer", f"Desfazer {n} gravação(ões) em cnpj_certificados agora?", parent=j):
            j.destroy()
            ao_confirmar()
    ctk.CTkButton(rodape, text="Cancelar", width=100, fg_color="gray40", hover_color="gray30",
                  command=j.destroy).pack(side="right")
    ctk.CTkButton(rodape, text=f"Desfazer {n}", width=160, fg_color=COR_VERMELHO, hover_color="#922b21",
                  command=confirmar).pack(side="right", padx=8)
