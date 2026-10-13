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

# ── Configuração ──────────────────────────────────────────────────────────────

SESSIONS_DIR      = captura.SESSIONS_DIR
ATUALIZAR_MS      = 5_000   # recarrega os JSONs a cada 5s
EM_USO_MINUTOS    = 30      # last_used_at mais recente que isso = "em uso"
NOME_TAREFA_WATCHDOG = "Session Watchdog"   # tarefa agendada que renova sessions

COR_ATIVA   = "#2e9e5b"
COR_INATIVA = "#c0392b"
COR_EM_USO  = "#d68910"
COR_LIVRE   = "gray55"

COLUNAS = [
    ("ID", 40), ("Certificado", 220), ("Pos.", 45), ("Sessão", 90),
    ("Login em", 120), ("Último uso", 110), ("Em uso", 110), ("Tempo em uso", 100),
    ("Cookie", 300), ("Ação", 240),
]


# ── Helpers ───────────────────────────────────────────────────────────────────

def ler_sessions() -> list[dict]:
    sessions = []
    for arquivo in SESSIONS_DIR.glob("*.json"):
        try:
            sessions.append(json.loads(arquivo.read_text(encoding="utf-8")))
        except Exception as e:
            sessions.append({"id": arquivo.stem, "nome": arquivo.name,
                             "status": "erro", "error_message": f"JSON inválido: {e}"})
    return sorted(sessions, key=lambda d: (str(type(d.get("id"))), d.get("id")))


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


def impedimento_chrome() -> str | None:
    """Detecta Chrome invisível (outra sessão do Windows) ou o Watchdog rodando.

    A tarefa agendada 'Session Watchdog' roda na sessão 0 (sem tela). O Chrome dela
    segura a porta 9222 e o perfil, então um Chrome aberto pelo painel nunca aparece
    — e um taskkill comum não consegue encerrá-lo (acesso negado).
    """
    minha_sessao = ctypes.c_ulong(0)
    ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(minha_sessao))

    em_outra = []
    for linha in _saida(["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/FO", "CSV", "/NH"]).splitlines():
        campos = [c.strip('"') for c in linha.split('","')]
        if len(campos) >= 4 and campos[0].lower().endswith("chrome.exe") and campos[3].isdigit():
            if int(campos[3]) != minha_sessao.value:
                em_outra.append(campos[1])

    saida_tarefa = _saida(["schtasks", "/Query", "/TN", NOME_TAREFA_WATCHDOG,
                           "/FO", "CSV", "/NH"]).lower()
    watchdog = "running" in saida_tarefa or "em execu" in saida_tarefa

    if not em_outra and not watchdog:
        return None
    partes = []
    if watchdog:
        partes.append(f"A tarefa agendada '{NOME_TAREFA_WATCHDOG}' está rodando agora.")
    if em_outra:
        partes.append(f"Há {len(em_outra)} processo(s) do Chrome em outra sessão do Windows "
                      f"(invisíveis; PIDs {', '.join(em_outra[:6])}).")
    partes.append("Eles seguram a porta 9222, então o Chrome do painel não aparece.\n\n"
                  "Em um terminal como ADMINISTRADOR rode:\n"
                  f'  schtasks /End /TN "{NOME_TAREFA_WATCHDOG}"\n'
                  "  taskkill /F /IM chrome.exe\n\n"
                  "E, para a tarefa não voltar a atrapalhar, desative-a enquanto usa o painel.")
    return "\n".join(partes)


# ── Interface ─────────────────────────────────────────────────────────────────

class LinhaSession:
    """Uma linha da tabela — widgets criados uma vez e atualizados no refresh."""

    def __init__(self, painel: "Painel", frame, linha: int, session_id):
        self.painel     = painel
        self.session_id = session_id
        self.inicio_uso = None   # quando a sequência de uso atual começou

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
        self.lbl_pos    = label(2)
        self.lbl_status = label(3, font=ctk.CTkFont(weight="bold"))
        self.lbl_login  = label(4)
        self.lbl_uso    = label(5)
        self.lbl_em_uso = label(6, font=ctk.CTkFont(weight="bold"))
        self.lbl_tempo  = label(7)

        cel_cookie = ctk.CTkFrame(frame, fg_color="transparent")
        cel_cookie.grid(row=linha, column=8, padx=6, pady=4, sticky="w")
        self.lbl_cookie = ctk.CTkLabel(cel_cookie, text="—", anchor="w", width=220,
                                       font=ctk.CTkFont(family="Consolas", size=11))
        self.lbl_cookie.pack(side="left")
        self.btn_copiar = ctk.CTkButton(cel_cookie, text="Copiar", width=60, height=24,
                                        command=self._copiar_cookie)
        self.cookie     = ""

        cel_acao = ctk.CTkFrame(frame, fg_color="transparent")
        cel_acao.grid(row=linha, column=9, padx=6, pady=4, sticky="w")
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
        self.lbl_pos.configure(text=str(data.get("posicao_windows", "—")))
        lotada = bool(data.get("indisponivel")) and not ativa
        self.lbl_status.configure(
            text="● Ativa" if ativa else "● Lotada" if lotada else "● Inativa",
            text_color=COR_ATIVA if ativa else COR_EM_USO if lotada else COR_INATIVA)
        self.lbl_login.configure(text=formatar_data(data.get("logged_in_at")))
        self.lbl_uso.configure(text=formatar_data(data.get("last_used_at")))

        erro = data.get("error_message")
        if erro and not ativa:
            self.lbl_erro.configure(text=erro)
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
            self.btn_acao.configure(text="Capturar sessão",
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
        self.geometry("1560x640")
        self.minsize(900, 400)

        self.login_em_andamento = None   # id da session com Chrome aberto p/ login manual
        self.capturando         = False
        self.abrindo            = False  # Chrome ainda subindo — "Concluir" fica bloqueado
        self._vigia             = 0      # token da thread que vigia se o Chrome fechou
        self.linhas: dict = {}

        # Cabeçalho
        topo = ctk.CTkFrame(self, fg_color="transparent")
        topo.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(topo, text="Sessions eCAC",
                     font=ctk.CTkFont(size=20, weight="bold")).pack(side="left")
        ctk.CTkButton(topo, text="Atualizar", width=90,
                      command=self.atualizar).pack(side="right")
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

    def atualizar(self):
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
        self.lbl_resumo.configure(
            text=f"{ativas}/{len(sessions)} ativas  ·  {em_uso} em uso  ·  "
                 f"atualizado {datetime.now():%H:%M:%S}"
        )

    def status(self, texto: str):
        self.lbl_status.configure(text=texto)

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
        problema = impedimento_chrome()
        if problema:
            messagebox.showerror("Não dá para abrir o Chrome agora", problema)
            return
        if not messagebox.askokcancel(
            "Capturar sessão",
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
