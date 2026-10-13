"""
painel_sessions.py
==================
Mini interface (customtkinter) para acompanhar as sessions do eCAC e
renová-las com login MANUAL — um humano resolve o captcha e seleciona o
certificado; o painel só abre o Chrome e captura os cookies no final.

Mostra, por certificado:
  - nome e posição na janela de certificados do Windows
  - status da session (ativa / inativa) e último erro
  - quando logou e quando foi usada pela última vez
  - se está EM USO (alguém pegou os cookies via API nos últimos EM_USO_MINUTOS)
  - o cookie capturado (header 'Cookie' pronto para copiar)

Login 100% manual: o painel detecta sozinho quando o Chrome chega em
cav.receita.fazenda.gov.br/ecac (login feito) e salva os cookies.

Uso:
    python painel_sessions.py
"""

import ctypes
import json
import os
import subprocess
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

import captura_manual as captura
import chrome_perfis
import restaurar_chromes

# ── Configuração ──────────────────────────────────────────────────────────────

SESSIONS_DIR      = captura.SESSIONS_DIR
ATUALIZAR_MS      = 5_000   # recarrega os JSONs a cada 5s
EM_USO_MINUTOS    = 30      # last_used_at mais recente que isso = "em uso"
F5_ATRASADO_MIN   = 12      # F5 da API (a cada 5 min) mais velho que isso = sessão sem manutenção
NOME_TAREFA_WATCHDOG = "Session Watchdog"   # tarefa agendada que renova sessions
API_URL           = os.getenv("API_URL", "http://localhost:3067")
API_SECRET        = os.getenv("API_SECRET", "naruto_ep_48_e_49")   # mesmo padrão do auth.middleware.js

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_EM_USO  = "#d68910"
COR_LIVRE   = "gray55"

COLUNAS = [
    ("ID", 40), ("Certificado", 220), ("Sessão", 90), ("Verificada", 100), ("Chrome", 110),
    ("Login em", 110), ("Último uso", 100), ("Em uso", 110), ("Tempo em uso", 95),
    ("Cookie", 290), ("Ação", 250),
]

_ultimo_bom: dict = {}   # arquivo → último JSON lido com sucesso


# ── Helpers ───────────────────────────────────────────────────────────────────

def ler_sessions() -> list[dict]:
    """Lê os JSONs. Se um arquivo estiver sendo gravado (JSON incompleto), usa a
    última leitura boa dele em vez de mostrar uma linha de erro que some no refresh."""
    sessions = []
    for arquivo in SESSIONS_DIR.glob("*.json"):
        try:
            data = json.loads(arquivo.read_text(encoding="utf-8"))
            _ultimo_bom[arquivo.name] = data
        except Exception as e:
            data = _ultimo_bom.get(arquivo.name) or {
                "id": int(arquivo.stem) if arquivo.stem.isdigit() else arquivo.stem,
                "nome": arquivo.name, "status": "erro", "error_message": f"JSON inválido: {e}"}
        sessions.append(data)
    return sorted(sessions, key=lambda d: (str(type(d.get("id"))), d.get("id")))


def api(metodo: str, caminho: str, timeout: float = 5):
    req = urllib.request.Request(API_URL + caminho, method=metodo, headers={"x-api-secret": API_SECRET})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def parse_iso(valor: str | None) -> datetime | None:
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def formatar_data(valor: str | None) -> str:
    dt = parse_iso(valor)
    return dt.astimezone().strftime("%d/%m %H:%M") if dt else "—"


def minutos_desde(valor: str | None) -> float | None:
    dt = parse_iso(valor)
    if not dt:
        return None
    return (datetime.now(tz=timezone.utc) - dt).total_seconds() / 60


def formatar_duracao(minutos: float | None) -> str:
    if minutos is None:
        return "—"
    total = int(minutos)
    return f"{total // 60}h {total % 60:02d}min" if total >= 60 else f"{total} min"


def _saida(cmd: list[str]) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15,
                              encoding="cp850", errors="replace").stdout
    except Exception:
        return ""


def impedimento_chrome(session_id) -> str | None:
    """Impede o login só se o Chrome DESTE certificado estiver invisível (em outra
    sessão do Windows, onde o painel não o enxerga nem consegue fechá-lo) ou se o
    Watchdog estiver rodando. Chromes de outros certificados não atrapalham."""
    minha_sessao = ctypes.c_ulong(0)
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(minha_sessao))

    em_outra = [str(p["pid"]) for p in chrome_perfis.processos_do_certificado(session_id)
                if p["sessao_windows"] != minha_sessao.value]

    saida_tarefa = _saida(["schtasks", "/Query", "/TN", NOME_TAREFA_WATCHDOG,
                           "/FO", "CSV", "/NH"]).lower()
    watchdog = "running" in saida_tarefa or "em execu" in saida_tarefa

    if not em_outra and not watchdog:
        return None
    partes = []
    if watchdog:
        partes.append(f"A tarefa agendada '{NOME_TAREFA_WATCHDOG}' está rodando agora.")
    if em_outra:
        partes.append(f"O Chrome deste certificado (porta {chrome_perfis.porta(session_id)}) está em outra "
                      f"sessão do Windows, invisível para você (PIDs {', '.join(em_outra[:6])}).")
    partes.append("Em um terminal como ADMINISTRADOR rode:\n"
                  f'  schtasks /End /TN "{NOME_TAREFA_WATCHDOG}"\n'
                  + "".join(f"  taskkill /F /T /PID {pid}\n" for pid in em_outra[:6]) +
                  "\nE, para a tarefa não voltar a atrapalhar, desative-a enquanto usa o painel.")
    return "\n".join(partes)


# ── Interface ─────────────────────────────────────────────────────────────────

class LinhaSession:
    """Uma linha da tabela — widgets criados uma vez e atualizados no refresh."""

    def __init__(self, painel: "Painel", frame, linha: int, session_id):
        self.painel     = painel
        self.session_id = session_id
        self.inicio_uso = None   # quando a sequência de uso atual começou
        self.data       = {}
        self.chrome_aberto = False

        def label(col, **kw):
            lbl = ctk.CTkLabel(frame, text="", anchor="w", **kw)
            lbl.grid(row=linha, column=col, padx=6, pady=4, sticky="w")
            return lbl

        self.lbl_id     = label(0)
        cel_nome        = ctk.CTkFrame(frame, fg_color="transparent")
        cel_nome.grid(row=linha, column=1, padx=6, pady=4, sticky="w")
        self.lbl_nome   = ctk.CTkLabel(cel_nome, text="", anchor="w",
                                       font=ctk.CTkFont(weight="bold"))
        self.lbl_nome.pack(anchor="w")
        self.lbl_erro   = ctk.CTkLabel(cel_nome, text="", anchor="w", text_color=COR_INATIVA,
                                       font=ctk.CTkFont(size=11), wraplength=210, justify="left")
        self.lbl_status = label(2, font=ctk.CTkFont(weight="bold"))
        self.lbl_verif  = label(3)
        self.lbl_chrome = label(4, font=ctk.CTkFont(weight="bold"))
        self.lbl_login  = label(5)
        self.lbl_uso    = label(6)
        self.lbl_em_uso = label(7, font=ctk.CTkFont(weight="bold"))
        self.lbl_tempo  = label(8)

        cel_cookie = ctk.CTkFrame(frame, fg_color="transparent")
        cel_cookie.grid(row=linha, column=9, padx=6, pady=4, sticky="w")
        self.lbl_cookie = ctk.CTkLabel(cel_cookie, text="—", anchor="w", width=210,
                                       font=ctk.CTkFont(family="Consolas", size=11))
        self.lbl_cookie.pack(side="left")
        self.btn_copiar = ctk.CTkButton(cel_cookie, text="Copiar", width=60, height=24,
                                        command=self._copiar_cookie)
        self.cookie     = ""

        cel_acao = ctk.CTkFrame(frame, fg_color="transparent")
        cel_acao.grid(row=linha, column=10, padx=6, pady=4, sticky="w")
        self.btn_acao = ctk.CTkButton(cel_acao, text="Capturar sessão", width=140,
                                      command=self._clicar_acao)
        self.btn_acao.pack(side="left")
        self.btn_cancelar = ctk.CTkButton(cel_acao, text="Cancelar", width=80,
                                          fg_color="gray40", hover_color="gray30",
                                          command=self.painel.cancelar_login)

    def atualizar(self, data: dict):
        self.data = data
        ativa = data.get("status") == "active"

        self.lbl_id.configure(text=str(data.get("id")))
        self.lbl_nome.configure(text=data.get("nome") or "—")
        lotada = bool(data.get("indisponivel"))
        if ativa:
            self.lbl_status.configure(text="● Ativa", text_color=COR_ATIVA)
        else:
            self.lbl_status.configure(text="● Lotada" if lotada else "● Inativa",
                                      text_color=COR_EM_USO if lotada else COR_INATIVA)
        self.lbl_login.configure(text=formatar_data(data.get("logged_in_at")))
        self.lbl_uso.configure(text=formatar_data(data.get("last_used_at")))

        # Verificada = último F5 da API (ou conferência do login). Atrasada = ninguém
        # está mantendo a sessão (API parada?) e ela pode já ter caído no eCAC.
        ref  = data.get("last_keepalive_at") or data.get("last_verified_at")
        mins = minutos_desde(ref)
        if not ativa or mins is None:
            self.lbl_verif.configure(text="—", text_color=COR_LIVRE)
        else:
            atrasada = mins > F5_ATRASADO_MIN
            self.lbl_verif.configure(text=f"há {formatar_duracao(mins)}" + (" ⚠" if atrasada else ""),
                                     text_color=COR_EM_USO if atrasada else COR_ATIVA)

        id_ = data.get("id")
        if isinstance(id_, int) and chrome_perfis.porta_aberta(id_):
            self.chrome_aberto = True
            self.lbl_chrome.configure(text=f"● :{chrome_perfis.porta(id_)}", text_color=COR_ATIVA)
        else:
            self.chrome_aberto = False
            self.lbl_chrome.configure(text="fechado", text_color=COR_LIVRE)

        erro = data.get("error_message")
        if erro and not ativa:
            self.lbl_erro.configure(text=erro)
            self.lbl_erro.pack(anchor="w")
        elif lotada:
            self.lbl_erro.configure(text="Lotada no eCAC (93003) até um login dar certo")
            self.lbl_erro.pack(anchor="w")
        else:
            self.lbl_erro.pack_forget()

        mins = minutos_desde(data.get("last_used_at"))
        em_uso = ativa and mins is not None and mins <= EM_USO_MINUTOS
        if em_uso:
            self.lbl_em_uso.configure(text=f"Sim (há {mins:.0f} min)", text_color=COR_EM_USO)
            # Início do uso = 1º last_used_at visto nesta sequência de uso
            if self.inicio_uso is None:
                self.inicio_uso = parse_iso(data.get("last_used_at"))
            decorrido = minutos_desde(self.inicio_uso.isoformat()) if self.inicio_uso else None
            self.lbl_tempo.configure(text=formatar_duracao(decorrido))
        else:
            self.inicio_uso = None
            self.lbl_em_uso.configure(text="Não", text_color=COR_LIVRE)
            self.lbl_tempo.configure(text="—")

        self.cookie = captura.cookie_header(data.get("cookies")) if ativa else ""
        if self.cookie:
            resumo = self.cookie if len(self.cookie) <= 32 else self.cookie[:32] + "…"
            self.lbl_cookie.configure(text=f"{resumo}  ({data.get('total_cookies', 0)})")
            self.btn_copiar.pack(side="left", padx=(6, 0))
        else:
            self.lbl_cookie.configure(text="—")
            self.btn_copiar.pack_forget()

        self._atualizar_botoes()

    def _copiar_cookie(self):
        self.painel.clipboard_clear()
        self.painel.clipboard_append(self.cookie)
        self.painel.status(f"Cookie de '{self.data.get('nome')}' copiado "
                           f"({len(self.cookie)} caracteres) — pronto para o header 'Cookie'.")

    def _atualizar_botoes(self):
        em_login = self.painel.login_em_andamento
        if em_login == self.session_id:
            ocupado = self.painel.capturando or self.painel.abrindo
            texto = ("Abrindo Chrome..." if self.painel.abrindo
                     else "Salvando..." if self.painel.capturando else "Concluir captura")
            self.btn_acao.configure(text=texto, fg_color=COR_ATIVA, hover_color="#24804a",
                                    state="disabled" if ocupado else "normal")
            self.btn_cancelar.pack(side="left", padx=(6, 0))
        else:
            ativa = getattr(self, "data", {}).get("status") == "active"
            self.btn_acao.configure(text="Refazer login" if ativa else "Capturar sessão",
                                    fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"],
                                    hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"],
                                    state="disabled" if em_login is not None else "normal")
            self.btn_cancelar.pack_forget()

    def _clicar_acao(self):
        if self.painel.login_em_andamento == self.session_id:
            self.painel.capturar_sessao(self.data)
        else:
            self.painel.iniciar_login(self.data)


class Painel(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Sessions eCAC")
        self.geometry("1720x660")
        self.minsize(900, 400)

        self.login_em_andamento = None   # id da session com Chrome aberto p/ login manual
        self.capturando         = False
        self.abrindo            = False  # Chrome ainda subindo — "Concluir" fica bloqueado
        self.verificando        = False  # F5 pela API em andamento (botão Atualizar)
        self.restaurando        = False  # abrindo os Chromes das sessões ativas
        self.api_online         = None   # None = ainda não checou
        self._vigia             = 0      # token da thread que vigia se o Chrome fechou
        self.linhas: dict = {}

        # Cabeçalho
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(topo, text="Sessions eCAC",
                     font=ctk.CTkFont(size=20, weight="bold")).pack(side="left")
        self.btn_atualizar = ctk.CTkButton(topo, text="Atualizar", width=110,
                                           command=self.verificar_agora)
        self.btn_atualizar.pack(side="right")
        self.btn_abrir = ctk.CTkButton(topo, text="Abrir Chromes ativos", width=160,
                                       fg_color="gray40", hover_color="gray30",
                                       command=self.abrir_chromes_ativos)
        self.btn_abrir.pack(side="right", padx=(0, 8))
        self.lbl_resumo = ctk.CTkLabel(topo, text="", font=ctk.CTkFont(size=13))
        self.lbl_resumo.pack(side="right", padx=16)

        # Tabela
        self.tabela = ctk.CTkScrollableFrame(self)
        self.tabela.pack(fill="both", expand=True, padx=16, pady=6)
        for col, (titulo, largura) in enumerate(COLUNAS):
            self.tabela.grid_columnconfigure(col, minsize=largura)
            ctk.CTkLabel(self.tabela, text=titulo, anchor="w", text_color="gray60",
                         font=ctk.CTkFont(size=12, weight="bold")).grid(
                row=0, column=col, padx=6, pady=(2, 6), sticky="w")

        # Barra de status
        self.lbl_status = ctk.CTkLabel(self, text="", anchor="w", font=ctk.CTkFont(size=12))
        self.lbl_status.pack(fill="x", padx=18, pady=(0, 10))

        self.atualizar()
        self._agendar_refresh()

    # ── Refresh ───────────────────────────────────────────────────────────────

    def _agendar_refresh(self):
        self.after(ATUALIZAR_MS, lambda: (self.atualizar(), self._agendar_refresh()))

    def _checar_api(self):
        """Pergunta à API se está no ar (em thread, para não travar a janela)."""
        def rodar():
            try:
                with urllib.request.urlopen(API_URL + "/api/health", timeout=1.5):
                    self.api_online = True
            except Exception:
                self.api_online = False
        threading.Thread(target=rodar, daemon=True).start()

    def atualizar(self):
        """Relê os arquivos agora (sem consultar o eCAC — para isso use o botão Atualizar)."""
        self._checar_api()
        sessions = ler_sessions()
        ids = [d.get("id") for d in sessions]

        if ids != list(self.linhas):
            for widget in self.tabela.grid_slaves():
                if int(widget.grid_info()["row"]) > 0:
                    widget.destroy()
            self.linhas = {sid: LinhaSession(self, self.tabela, i + 1, sid)
                           for i, sid in enumerate(ids)}

        for data in sessions:
            self.linhas[data.get("id")].atualizar(data)

        ativas = sum(1 for d in sessions if d.get("status") == "active")
        em_uso = sum(1 for l in self.linhas.values() if l.lbl_em_uso.cget("text") != "Não")
        chromes = sum(1 for l in self.linhas.values() if l.chrome_aberto)

        recentes = [parse_iso(d.get("last_keepalive_at")) for d in sessions if d.get("status") == "active"]
        recentes = [r for r in recentes if r]
        if self.api_online is None:
            api_txt, api_cor = "API ?", None
        elif not self.api_online:
            api_txt, api_cor = "API OFFLINE: ninguém está dando F5, as sessões vão cair", COR_INATIVA
        elif ativas and (not recentes or minutos_desde(max(recentes).isoformat()) > F5_ATRASADO_MIN):
            api_txt, api_cor = "API online, mas sem F5 recente", COR_EM_USO
        else:
            ultimo = f" · último F5 há {formatar_duracao(minutos_desde(max(recentes).isoformat()))}" if recentes else ""
            api_txt, api_cor = f"API online{ultimo}", COR_ATIVA

        self.lbl_resumo.configure(
            text=f"{ativas}/{len(sessions)} ativas  ·  {chromes} Chrome(s) aberto(s)  ·  {em_uso} em uso  ·  "
                 f"{api_txt}  ·  lido {datetime.now():%H:%M:%S}",
            text_color=api_cor or ctk.ThemeManager.theme["CTkLabel"]["text_color"])

    def status(self, texto: str):
        self.lbl_status.configure(text=texto)

    # ── Botões do topo ────────────────────────────────────────────────────────

    def verificar_agora(self):
        """Atualizar de verdade: a API dá F5 em cada sessão ativa agora (o mesmo ciclo de
        5 min), confere o titular e grava o resultado nos arquivos; depois relê a tabela."""
        if self.verificando:
            return
        self.verificando = True
        self.btn_atualizar.configure(state="disabled", text="Verificando...")
        self.atualizar()
        self.status("Verificando no eCAC: F5 em cada sessão ativa (pode levar ~10s por sessão)...")

        def pronto(res, err):
            self.verificando = False
            self.btn_atualizar.configure(state="normal", text="Atualizar")
            self.atualizar()
            if err:
                self.status(f"API fora do ar ({err}). A tabela mostra só o que está nos arquivos; "
                            f"as sessões NÃO estão sendo mantidas. Suba com: pm2 start pm2.config.js")
            elif res.get("ocupado"):
                self.status("A API já está fazendo uma verificação — aguarde e clique de novo.")
            else:
                itens = res.get("resultado", [])
                if not itens:
                    self.status("Nenhuma sessão ativa para verificar.")
                else:
                    self.status("Verificado agora: " + " | ".join(
                        f"{i['nome']}: {i['resultado']}" for i in itens))

        self._em_thread(lambda: api("POST", "/api/sessions/keepalive", timeout=240), pronto)

    def abrir_chromes_ativos(self):
        """Abre (e deixa aberto) o Chrome de cada sessão ativa que ainda não tem um."""
        if self.restaurando or self.login_em_andamento is not None:
            self.status("Termine o login em andamento antes de abrir os Chromes."
                        if self.login_em_andamento is not None else "Já estou abrindo os Chromes...")
            return
        self.restaurando = True
        self.btn_abrir.configure(state="disabled", text="Abrindo...")

        def alvo():
            return restaurar_chromes.restaurar_ativos(
                ao_progredir=lambda t: self.after(0, lambda: self.status(t.strip())))

        def pronto(res, err):
            self.restaurando = False
            self.btn_abrir.configure(state="normal", text="Abrir Chromes ativos")
            self.atualizar()
            if err:
                self.status(f"Erro ao abrir os Chromes: {err}")
                return
            self.status("Chromes: " + " | ".join(f"{r['nome']}: {r['resultado']}" for r in res)
                        if res else "Nenhuma sessão ativa para abrir.")

        self._em_thread(alvo, pronto)

    def _redesenhar_botoes(self):
        for linha in self.linhas.values():
            linha._atualizar_botoes()

    def _em_thread(self, alvo, ao_terminar):
        """Roda `alvo` fora da thread da UI e chama `ao_terminar(resultado, erro)` nela."""
        def rodar():
            try:
                res, err = alvo(), None
            except Exception as e:
                res, err = None, e
            self.after(0, lambda: ao_terminar(res, err))
        threading.Thread(target=rodar, daemon=True).start()

    # ── Login manual ──────────────────────────────────────────────────────────

    def iniciar_login(self, data: dict):
        nome = data.get("nome")
        if self.restaurando:
            self.status("Aguarde: estou abrindo os Chromes das sessões ativas.")
            return
        problema = impedimento_chrome(data.get("id"))
        if problema:
            messagebox.showerror("Não dá para abrir o Chrome agora", problema)
            return
        aviso_ativa = ""
        if data.get("status") == "active":
            aviso_ativa = ("ATENÇÃO: esta sessão está ATIVA. Refazer o login fecha o Chrome dela "
                           "(se estiver aberto) e troca os cookies; se o login falhar, ela fica sem Chrome.\n\n")
        if not messagebox.askokcancel(
            "Capturar sessão",
            f"{aviso_ativa}"
            f"Abrir o Chrome para logar com o certificado:\n\n"
            f"  {data.get('razao_social') or nome}\n"
            f"  CNPJ {captura.formatar_cnpj(data.get('cnpj')) if data.get('cnpj') else '(não cadastrado)'}\n\n"
            f"O titular é conferido ao chegar no portal: outro certificado NÃO é salvo nesta sessão.\n\n"
            f"Abre o Chrome deste certificado (porta {chrome_perfis.porta(data.get('id'))}). "
            f"Os Chromes dos outros certificados continuam abertos.\n\n"
            f"Quando o Chrome chegar no portal (/ecac) o painel salva a sessão sozinho.",
        ):
            return

        self.login_em_andamento = data.get("id")
        self.abrindo = True
        self._redesenhar_botoes()
        self.status(f"Abrindo Chrome para {nome}...")

        def abrir():
            captura.abrir_chrome(data.get("id"))
            # Só libera o login quando a porta de debug responde de fato
            for _ in range(30):
                if captura.url_atual_chrome() is not None:
                    return
                time.sleep(1)
            raise RuntimeError(f"o Chrome não respondeu na porta {captura.CDP_PORT} em 30s")

        def pronto(_, err):
            self.abrindo = False
            if err:
                self.login_em_andamento = None
                self._redesenhar_botoes()
                self.status(f"Erro ao abrir o Chrome: {err}")
                return
            self._redesenhar_botoes()
            self._iniciar_vigia()
            self.status(
                f"Faça o login no Chrome com o certificado '{nome}' (resolva o captcha "
                f"e selecione o certificado). Ao chegar no portal (/ecac) a sessão é salva sozinha."
            )

        self._em_thread(abrir, pronto)

    def _iniciar_vigia(self):
        """Avisa se o Chrome for fechado enquanto a pessoa ainda está logando."""
        self._vigia += 1
        token = self._vigia

        session_id = self.login_em_andamento

        def vigiar():
            falhas = 0
            while token == self._vigia and self.login_em_andamento is not None:
                time.sleep(2)
                url = captura.url_atual_chrome()
                falhas = 0 if url else falhas + 1
                if token != self._vigia or self.capturando:
                    continue
                if captura.certificado_lotado(url=url):
                    self.after(0, lambda: self._lotado(session_id))
                    return
                if captura.login_concluido(url):
                    # Chegou em /ecac = login feito e cookies prontos
                    self.after(0, lambda: self._auto_capturar(session_id, url))
                    return
                if falhas >= 3:
                    self.after(0, self._chrome_fechou)
                    return

        threading.Thread(target=vigiar, daemon=True).start()

    def _auto_capturar(self, session_id, url: str):
        linha = self.linhas.get(session_id)
        if self.login_em_andamento != session_id or self.capturando or not linha:
            return
        self.status(f"Portal eCAC detectado ({url}) — salvando a sessão...")
        self._capturar(linha.data, espera_s=captura.ESPERA_POS_LOGIN_S)

    def _lotado(self, session_id):
        if self.login_em_andamento != session_id:
            return
        nome = (self.linhas[session_id].data.get("nome") if session_id in self.linhas else session_id)
        captura.marcar_lotado(session_id, "captura manual pelo painel")
        self._vigia += 1
        self.login_em_andamento = None
        self.atualizar()
        self.status(f"✗ '{nome}' está LOTADO (eCAC 93003) — marcado como indisponível; "
                    f"a API avisa os clientes para usar outro certificado até a liberação.")
        messagebox.showwarning(
            "Certificado lotado",
            f"O eCAC recusou o login de '{nome}': limite de dispositivos conectados (código 93003).\n\n"
            f"A sessão foi marcada como INDISPONÍVEL. Quem pedir esse certificado pela API "
            f"recebe o aviso para usar outro até a liberação.\n\n"
            f"Para liberar: depois que alguém clicar em 'Sair com Segurança' em outro dispositivo, "
            f"faça a captura de novo — um login com sucesso libera o certificado.",
        )

    def _chrome_fechou(self):
        self.login_em_andamento = None
        self._redesenhar_botoes()
        self.status("O Chrome foi fechado antes de concluir. Clique em 'Capturar sessão' para tentar de novo.")

    def cancelar_login(self):
        self._vigia += 1
        self.abrindo = False
        self.login_em_andamento = None
        self.capturando         = False
        self._redesenhar_botoes()
        self.status("Captura cancelada.")

    def capturar_sessao(self, data: dict):
        url = captura.url_atual_chrome()
        if url is None:
            messagebox.showerror("Concluir captura",
                                 f"Não encontrei o Chrome na porta {captura.CDP_PORT}. "
                                 "Ele foi fechado? Cancele e inicie o login de novo.")
            return
        if not captura.login_concluido(url):
            messagebox.showwarning(
                "Concluir captura",
                f"O login ainda não terminou — o Chrome está em:\n\n{url}\n\n"
                f"Faça o login até entrar no portal do eCAC (/ecac) e clique de novo.",
            )
            return
        self._capturar(data)

    def _capturar(self, data: dict, espera_s: float = 0):
        session_id = data.get("id")
        self.capturando = True
        self._redesenhar_botoes()
        self.status("Capturando cookies...")

        def capturar():
            time.sleep(espera_s)
            cookies = captura.extrair_cookies()
            if not cookies:
                raise RuntimeError("Nenhum cookie capturado — o login foi concluído?")
            captura.salvar_conferido(session_id, cookies)
            return len(cookies)

        def pronto(total, err):
            self.capturando = False
            if err:
                self._redesenhar_botoes()
                self._iniciar_vigia()   # volta a vigiar; o botão manual segue disponível
                self.status(f"Falha ao capturar: {err}")
                return
            self._vigia += 1
            self.login_em_andamento = None
            self.atualizar()
            self.status(f"✓ Session {session_id} ({data.get('nome')}) salva | {total} cookies "
                        f"— o cookie já aparece na coluna 'Cookie'.")

        self._em_thread(capturar, pronto)


if __name__ == "__main__":
    ctk.set_appearance_mode("system")
    ctk.set_default_color_theme("blue")
    Painel().mainloop()
