"""
login_automatico.py
===================
"Login automático" do app desktop: uma automação que fica rodando e loga sozinha as sessões de
certificado pendentes (inativas ou sem login), usando as SESSÕES GOOGLE como navegador de partida.

Para cada sessão pendente (certificado C, sessão N):
  1. Reserva uma sessão Google livre na API (POST /api/google/reservas).
  2. Abre um Chrome limpo com o user agent da sessão Google, injeta os cookies + storage dela e abre a
     página inicial do portal (servicos.receitafederal.gov.br).
  3. Clica em "Entrar com gov.br" → cai no SSO (sso.acesso.gov.br).
  4. Clica em "Seu certificado digital". O Chrome pede o certificado (janela "Selecione um certificado"):
     quem responde é a política AutoSelectCertificateForUrls do Chrome, que o app grava no registro do
     Windows SÓ durante esse login, apontando para o certificado de C (CN do titular + CN do emissor, lidos
     do repositório de certificados do Windows). Assim nenhuma janela nativa precisa de clique.
  5. De volta ao portal, abre "Minhas Autorizações de Acesso", confere o CNPJ logado e envia a sessão para
     a API (POST /api/sessions/C/N/cookies), que testa na hora.
  6. Fecha o Chrome, apaga a política (devolve o que havia antes) e devolve a sessão Google.

Uma sessão por vez. Sessão que falha espera um pouco antes de tentar de novo (1, 5, 15, 30 min).
Se aparecer um hCaptcha na tela, o robô espera alguém resolver no próprio Chrome (até ESPERA_CAPTCHA_S).

Este módulo não tem interface: o app (receita_app.py) cria o LoginAutomatico, passa a API e recebe os
eventos (log, etapa, fim) por um callback.
"""

import base64
import json
import os
import random
import re
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from chrome_local import CdpSessao, ChromeLocal, injetar_sessao

WINDOWS = os.name == "nt"
SEM_JANELA = 0x08000000 if WINDOWS else 0          # CREATE_NO_WINDOW: o PowerShell não pisca na tela

PORTA_AUTO       = 9370                            # Chrome do login automático (não briga com 9333/9350/9400+)
URL_PORTAL       = "https://servicos.receitafederal.gov.br/"
HOST_RECEITA     = "servicos.receitafederal.gov.br"
DOMINIO_SSO      = "acesso.gov.br"                 # sso.acesso.gov.br e certificado.sso.acesso.gov.br
PADRAO_POLITICA  = "https://[*.]acesso.gov.br"
CHAVE_POLITICA   = r"Software\Policies\Google\Chrome\AutoSelectCertificateForUrls"

ESPERA_PORTAL_S        = 45     # página inicial até aparecer o "Entrar com gov.br"
ESPERA_SSO_S           = 45     # clique no "Entrar com gov.br" até o SSO mostrar "Seu certificado digital"
ESPERA_CERTIFICADO_S   = 60     # clique no certificado até voltar ao portal
ESPERA_CAPTCHA_S       = 120    # hCaptcha na tela: quanto esperar alguém resolver (0 = desiste na hora)
ESPERA_AUTORIZACOES_S  = 60     # "Minhas Autorizações de Acesso" carregar
DURACAO_RESERVA_GOOGLE = 15 * 60
ESPERA_GOOGLE_LIVRE_S  = 30     # sem sessão Google livre: espera na fila da API até isso
PAUSA_ENTRE_LOGINS_S   = 5
INTERVALO_RODADA_S     = 60     # sem nada pendente: confere de novo depois disso
SEM_GOOGLE_PAUSA_S     = 60     # sem sessão Google livre: tenta de novo depois disso
ESPERAS_FALHA_S        = [60, 5 * 60, 15 * 60, 30 * 60]
PAUSA_CERTIFICADO_S    = 30 * 60   # certificado com problema (não instalado, CNPJ trocado, logins se derrubando)
CACHE_CERTIFICADOS_S   = 10 * 60

RE_ENTRAR_GOV   = r"entrar\s+com"
RE_CERTIFICADO  = r"certificado\s+digital(?!\s*em\s+nuvem)"
RE_AUTORIZAR    = r"^\s*autorizar\s*$"


def so_digitos(v) -> str:
    return re.sub(r"\D", "", str(v or ""))


def host(url: str | None) -> str:
    return urlparse(url or "").hostname or ""


def no_sso(url: str | None) -> bool:
    h = host(url)
    return h == DOMINIO_SSO or h.endswith("." + DOMINIO_SSO)


def no_portal(url: str | None) -> bool:
    return host(url) == HOST_RECEITA


class ErroConfiguracao(RuntimeError):
    """Algo na máquina impede o login automático (não é Windows, política sem permissão...)."""


class Falha(RuntimeError):
    """A tentativa de login não deu certo. `pausa_certificado` = o problema é do certificado todo."""

    def __init__(self, mensagem: str, etapa: str = "", pausa_certificado: bool = False):
        super().__init__(mensagem)
        self.etapa, self.pausa_certificado = etapa, pausa_certificado


class SemSessaoGoogle(RuntimeError):
    """Nenhuma sessão Google livre na API agora (não conta como falha da sessão de certificado)."""


class Parado(RuntimeError):
    """O operador clicou em Parar."""


# ── Repositório de certificados do Windows ────────────────────────────────────

PS_CERTIFICADOS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$t = [System.Security.Cryptography.X509Certificates.X509NameType]::SimpleName
$lista = @(Get-ChildItem Cert:\CurrentUser\My | Where-Object { $_.HasPrivateKey } | ForEach-Object {
  [pscustomobject]@{
    cn         = $_.GetNameInfo($t, $false)
    emissor_cn = $_.GetNameInfo($t, $true)
    sujeito    = $_.Subject
    inicio     = $_.NotBefore.ToUniversalTime().ToString('o')
    validade   = $_.NotAfter.ToUniversalTime().ToString('o')
    thumbprint = $_.Thumbprint
  } })
ConvertTo-Json -InputObject $lista -Compress
"""


def _codificar(script: str) -> str:
    """-EncodedCommand: o script vai inteiro, sem problema de aspas nem de quebra de linha."""
    return base64.b64encode(script.encode("utf-16-le")).decode()


def _powershell(script: str, timeout: float = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-EncodedCommand", _codificar(script)],
                          capture_output=True, timeout=timeout, creationflags=SEM_JANELA)


def certificados_windows() -> list[dict]:
    """Certificados com chave privada do usuário (Pessoal / CurrentUser\\My): os que o Chrome oferece."""
    if not WINDOWS:
        raise ErroConfiguracao("o login automático só funciona no Windows (certificados do Windows + política do Chrome)")
    r = _powershell(PS_CERTIFICADOS)
    saida = r.stdout.decode("utf-8", "replace").strip().lstrip("﻿")
    if r.returncode != 0 or not saida:
        erro = r.stderr.decode("utf-8", "replace").strip()[:300]
        raise ErroConfiguracao(f"não consegui ler os certificados do Windows: {erro or 'sem resposta do PowerShell'}")
    dados = json.loads(saida)
    return dados if isinstance(dados, list) else [dados]


def _data(iso: str | None) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def escolher_certificado(cnpj: str, lista: list[dict], agora: datetime | None = None) -> dict:
    """O certificado do CNPJ (e-CNPJ ICP-Brasil: CN = "RAZÃO SOCIAL:CNPJ"). Entre vários, o válido
    que vence por último. Sem nenhum válido: Falha com o motivo."""
    cnpj = so_digitos(cnpj)
    agora = agora or datetime.now(tz=timezone.utc)
    padrao = re.compile(rf"(?<!\d){cnpj}(?!\d)")
    do_cnpj = [c for c in lista if padrao.search(so_digitos_separado(c.get("cn"))) or
               padrao.search(so_digitos_separado(c.get("sujeito")))]
    if not do_cnpj:
        raise Falha(f"nenhum certificado do CNPJ {cnpj} instalado nesta máquina (Windows › certificados do usuário › "
                    f"Pessoal)", "certificado", pausa_certificado=True)
    validos = [c for c in do_cnpj if (_data(c.get("inicio")) or agora) <= agora <= (_data(c.get("validade")) or agora)]
    if not validos:
        venc = max((c.get("validade") or "")[:10] for c in do_cnpj)
        raise Falha(f"o certificado do CNPJ {cnpj} está vencido (validade {venc})", "certificado",
                    pausa_certificado=True)
    return max(validos, key=lambda c: c.get("validade") or "")


def so_digitos_separado(texto) -> str:
    """Troca cada trecho que não é dígito por um espaço: '44.158.057/0001-99' → '44 158 057 0001 99'
    não casa com o CNPJ, mas 'EMPRESA:44158057000199' casa (o CN do e-CNPJ traz o CNPJ sem pontuação)."""
    return re.sub(r"\D+", " ", str(texto or ""))


def filtro_politica(cert_windows: dict) -> str:
    """O valor da AutoSelectCertificateForUrls que escolhe este certificado no gov.br."""
    filtro = {"SUBJECT": {"CN": cert_windows["cn"]}}
    if cert_windows.get("emissor_cn"):
        filtro["ISSUER"] = {"CN": cert_windows["emissor_cn"]}
    return json.dumps({"pattern": PADRAO_POLITICA, "filter": filtro}, ensure_ascii=False)


# ── Política AutoSelectCertificateForUrls (registro do Windows) ───────────────

class PoliticaCertificado:
    """Grava a política só durante o login e devolve o que havia antes.

    O que havia antes fica num arquivo (backup) até ser devolvido: se o app cair no meio, a próxima
    partida do login automático devolve. O Chrome lê a política ao abrir (e acompanha o registro)."""

    def __init__(self, arquivo_backup: Path):
        self.arquivo = arquivo_backup
        self._trava = threading.Lock()

    @staticmethod
    def _winreg():
        import winreg
        return winreg

    def _hives(self):
        w = self._winreg()
        return [("HKCU", w.HKEY_CURRENT_USER), ("HKLM", w.HKEY_LOCAL_MACHINE)]

    def _valores(self, chave) -> dict:
        w = self._winreg()
        valores, i = {}, 0
        while True:
            try:
                nome, valor, tipo = w.EnumValue(chave, i)
            except OSError:
                return valores
            if isinstance(valor, (str, int)):         # a política só tem textos (REG_SZ)
                valores[nome] = [valor, tipo]
            i += 1

    def _limpar(self, chave):
        w = self._winreg()
        for nome in list(self._valores(chave)):
            w.DeleteValue(chave, nome)

    def aplicar(self, valor: str):
        if not WINDOWS:
            raise ErroConfiguracao("a seleção automática do certificado só existe no Chrome do Windows")
        w = self._winreg()
        with self._trava:
            self._devolver()                       # nada de política de um login anterior
            negado = None
            for nome, hive in self._hives():
                try:
                    chave = w.CreateKeyEx(hive, CHAVE_POLITICA, 0, w.KEY_READ | w.KEY_WRITE)
                except PermissionError as e:
                    negado = e
                    continue
                try:
                    anteriores = self._valores(chave)
                    self.arquivo.parent.mkdir(parents=True, exist_ok=True)
                    self.arquivo.write_text(json.dumps({"hive": nome, "valores": anteriores}), encoding="utf-8")
                    self._limpar(chave)
                    w.SetValueEx(chave, "1", 0, w.REG_SZ, valor)
                    return nome
                except PermissionError as e:
                    negado = e
                    self.arquivo.unlink(missing_ok=True)
                finally:
                    w.CloseKey(chave)
            raise ErroConfiguracao(
                "sem permissão para gravar a política do Chrome no registro "
                f"(HKCU\\{CHAVE_POLITICA}): clique em 'Preparar esta máquina' na página Login automático "
                f"(pede o administrador uma vez). [{negado}]")

    def devolver(self):
        """Tira a política do login e devolve os valores que havia antes."""
        if not WINDOWS:
            return
        with self._trava:
            self._devolver()

    def _devolver(self):
        if not self.arquivo.exists():
            return
        w = self._winreg()
        backup = json.loads(self.arquivo.read_text(encoding="utf-8"))
        hive = dict(self._hives())[backup["hive"]]
        try:
            chave = w.CreateKeyEx(hive, CHAVE_POLITICA, 0, w.KEY_READ | w.KEY_WRITE)
        except FileNotFoundError:
            self.arquivo.unlink(missing_ok=True)
            return
        try:
            self._limpar(chave)
            for nome, (valor, tipo) in backup["valores"].items():
                w.SetValueEx(chave, nome, 0, tipo, valor)
        finally:
            w.CloseKey(chave)
        self.arquivo.unlink(missing_ok=True)

    @staticmethod
    def preparar_maquina() -> str:
        """Uma vez por máquina/usuário: cria a chave da política e dá permissão de escrita ao usuário
        (o Windows costuma deixar Software\\Policies só para leitura). Pede o administrador (UAC)."""
        if not WINDOWS:
            raise ErroConfiguracao("só no Windows")
        r = _powershell("[System.Security.Principal.WindowsIdentity]::GetCurrent().User.Value", 30)
        sid = r.stdout.decode("utf-8", "replace").strip()
        if not sid.startswith("S-"):
            raise ErroConfiguracao("não consegui identificar o usuário do Windows")
        caminho = f"Registry::HKEY_USERS\\{sid}\\{CHAVE_POLITICA}"
        script = (
            f"$p = '{caminho}'; New-Item -Path $p -Force | Out-Null; $acl = Get-Acl $p; "
            f"$id = New-Object System.Security.Principal.SecurityIdentifier('{sid}'); "
            "$regra = New-Object System.Security.AccessControl.RegistryAccessRule($id, 'FullControl', "
            "'ContainerInherit', 'None', 'Allow'); $acl.SetAccessRule($regra); Set-Acl -Path $p -AclObject $acl"
        )
        r = _powershell(
            "$ErrorActionPreference = 'Stop'; Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
            f"-ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-EncodedCommand','{_codificar(script)}'", 300)
        if r.returncode != 0:
            raise ErroConfiguracao("a preparação foi cancelada ou falhou: "
                                   + r.stderr.decode("utf-8", "replace").strip()[:300])
        import winreg
        try:
            winreg.CloseKey(winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, CHAVE_POLITICA, 0,
                                               winreg.KEY_READ | winreg.KEY_WRITE))
        except PermissionError:
            raise ErroConfiguracao("a preparação rodou, mas o usuário continua sem permissão de escrita na chave "
                                   "da política. Rode o app como administrador.") from None
        return sid


# ── Chrome do login automático ────────────────────────────────────────────────

JS_ACHAR = r"""
((padrao, ids) => {
  const re = new RegExp(padrao, 'i');
  const todos = function* (raiz) {
    for (const e of raiz.querySelectorAll('*')) { yield e; if (e.shadowRoot) yield* todos(e.shadowRoot); }
  };
  const visivel = e => {
    const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const st = getComputedStyle(e);
    return st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
  };
  const texto = e => ((e.innerText || e.textContent || '') + ' ' + (e.getAttribute('aria-label') || '') + ' '
    + [...e.querySelectorAll('img')].map(i => i.alt || '').join(' ')).replace(/\s+/g, ' ').trim();
  let alvo = null;
  for (const id of ids) {
    const e = document.getElementById(id);
    if (e && visivel(e)) { alvo = e; break; }
  }
  if (!alvo) {
    const cands = [];
    for (const e of todos(document)) {
      if (!e.matches('button, a, [role=button], input[type=button], input[type=submit]')) continue;
      if (e.disabled || !visivel(e)) continue;
      const t = texto(e);
      if (t && t.length <= 120 && re.test(t)) cands.push(e);
    }
    const area = e => { const r = e.getBoundingClientRect(); return r.width * r.height; };
    cands.sort((a, b) => area(b) - area(a));
    alvo = cands[0] || null;
  }
  if (!alvo) return null;
  alvo.scrollIntoView({block: 'center', inline: 'center'});
  const r = alvo.getBoundingClientRect();
  return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height, texto: texto(alvo).slice(0, 80)};
})(%s, %s)
"""

JS_SITUACAO_SSO = r"""
(() => {
  const naTela = e => {
    const r = e.getBoundingClientRect(), st = getComputedStyle(e);
    return r.width > 60 && r.height > 60 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth
      && st.visibility !== 'hidden' && st.display !== 'none' && st.opacity !== '0';
  };
  const captcha = [...document.querySelectorAll('iframe')]
    .some(f => /hcaptcha|recaptcha/i.test(f.src || '') && /challenge|bframe/i.test(f.src || '') && naTela(f));
  const erros = [...document.querySelectorAll('[role=alert], .br-message.danger, .br-message.is-danger, .alert-danger, .error, .erro')]
    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; })
    .map(e => (e.innerText || '').replace(/\s+/g, ' ').trim()).filter(t => t.length > 3);
  return JSON.stringify({captcha, erro: erros[0] || null, url: location.href});
})()
"""


class ChromeAutomatico(ChromeLocal):
    """Chrome limpo (perfil novo a cada login) com o user agent da sessão Google."""

    def __init__(self, perfis_dir: Path, user_agent: str | None):
        super().__init__(PORTA_AUTO, perfis_dir / "automatico", "about:blank", user_agent=user_agent)
        self.s: CdpSessao | None = None
        self.aba_id: str | None = None

    def conectar(self, aba: dict | None = None):
        """Conecta (ou troca) a conversa CDP com a aba (padrão: a primeira)."""
        aba = aba or (self.abas() or [None])[0]
        if not aba:
            raise Falha("o Chrome abriu sem nenhuma aba", "chrome")
        if self.s:
            self.s.fechar()
        self.s, self.aba_id = CdpSessao(aba["webSocketDebuggerUrl"], timeout=20), aba["id"]
        self.s.chamar("Page.enable")
        return self.s

    def url(self) -> str:
        """URL da aba (pelo /json: responde mesmo com a janela do certificado aberta)."""
        for aba in self.abas() or []:
            if aba.get("id") == self.aba_id:
                return aba.get("url", "")
        return ""

    def seguir_aba(self, condicao) -> str:
        """Se o site abriu o passo seguinte numa aba nova, passa a conversar com ela. Retorna a URL atual."""
        abas = self.abas()
        if abas is None:
            raise Falha("o Chrome foi fechado", "chrome")
        atual = next((a for a in abas if a.get("id") == self.aba_id), None)
        if atual and condicao(atual.get("url")):
            return atual["url"]
        nova = next((a for a in abas if a.get("id") != self.aba_id and condicao(a.get("url"))), None)
        if nova:
            self.conectar(nova)
            return nova["url"]
        return atual.get("url", "") if atual else ""

    def avaliar(self, expressao: str):
        return self.s.avaliar(expressao)

    def achar(self, padrao: str, ids: list[str] | None = None) -> dict | None:
        try:
            return self.avaliar(JS_ACHAR % (json.dumps(padrao), json.dumps(ids or [])))
        except Exception:
            return None

    def clicar(self, alvo: dict):
        """Clique de mouse "de verdade" (Input.dispatchMouseEvent: evento confiável, como o de uma pessoa)."""
        folga_x, folga_y = min(alvo["w"] / 4, 6), min(alvo["h"] / 4, 4)
        x = alvo["x"] + random.uniform(-folga_x, folga_x)
        y = alvo["y"] + random.uniform(-folga_y, folga_y)
        for passo in range(3):                               # chega perto aos poucos
            self.s.chamar("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x - 30 * (2 - passo),
                                                       "y": y - 12 * (2 - passo)})
            time.sleep(random.uniform(0.05, 0.12))
        self.s.chamar("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        time.sleep(random.uniform(0.15, 0.35))
        base = {"x": x, "y": y, "button": "left", "clickCount": 1}
        self.s.chamar("Input.dispatchMouseEvent", {"type": "mousePressed", **base})
        time.sleep(random.uniform(0.06, 0.14))
        self.s.chamar("Input.dispatchMouseEvent", {"type": "mouseReleased", **base})

    def print_tela(self, arquivo: Path):
        try:
            dados = self.s.chamar("Page.captureScreenshot", {"format": "png"}).get("data")
            if dados:
                arquivo.parent.mkdir(parents=True, exist_ok=True)
                arquivo.write_bytes(base64.b64decode(dados))
                return arquivo
        except Exception:
            pass
        return None

    def fechar(self):
        if self.s:
            self.s.fechar()
            self.s = None
        super().fechar()


# ── O robô ────────────────────────────────────────────────────────────────────

class LoginAutomatico:
    """Fica rodando numa thread: confere as sessões de certificado na API e loga as pendentes, uma por vez.

    api              o objeto Api do app (sessions, google_reservar, google_concluir, enviar_login, ...)
    capturar_login   função(chrome) → dados do login (cookies gov.br, storage, user agent, titular_cnpj)
    eventos          função(tipo, texto, extra): "log", "etapa", "sucesso", "falha", "fim"
    pode_logar       função() → False enquanto um login manual estiver aberto (a política do Chrome
                     escolheria o certificado dele também)
    erros_fatais     exceções que param o robô (ex.: a sessão da pessoa no app venceu)
    """

    def __init__(self, api, capturar_login, perfis_dir: Path, pasta_dados: Path, url_autorizacoes: str,
                 eventos, pode_logar=lambda: True, erros_fatais: tuple = (), cliente: str = "login automático"):
        self.api, self.capturar_login = api, capturar_login
        self.perfis_dir, self.pasta = perfis_dir, pasta_dados
        self.url_autorizacoes = url_autorizacoes
        self._eventos, self._pode_logar, self._fatais = eventos, pode_logar, erros_fatais
        self.cliente = cliente
        self.politica = PoliticaCertificado(pasta_dados / "politica_backup.json")
        self.espera_captcha_s = ESPERA_CAPTCHA_S
        self.certificados: set[int] | None = None   # None = todos
        self._parar = threading.Event()
        self._thread: threading.Thread | None = None
        self._chrome: ChromeAutomatico | None = None
        self._falhas: dict[tuple, int] = {}          # (cert, n) → falhas seguidas
        self._proxima: dict = {}                     # (cert, n) ou cert → quando pode tentar de novo
        self._erros: dict = {}                       # (cert, n) ou cert → último erro (para a tela)
        self._cert_windows: tuple[float, list] = (0.0, [])
        self._logadas: dict[int, set] = {}            # certificado → sessões logadas desde a última conferência
        self.alvo: tuple | None = None               # (cert, n) em andamento
        self.logando = False                         # com a política gravada / Chrome do login aberto
        self.contagem = {"sucessos": 0, "falhas": 0}

    # ── controle ──
    @property
    def rodando(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def iniciar(self, certificados: set[int] | None = None):
        if self.rodando:
            return
        self.certificados = certificados
        self._parar.clear()
        self._falhas.clear()
        self._proxima.clear()
        self._erros.clear()
        self._logadas.clear()
        self.contagem = {"sucessos": 0, "falhas": 0}
        self._thread = threading.Thread(target=self._rodar, daemon=True, name="login-automatico")
        self._thread.start()

    def parar(self):
        """Pede para parar: fecha o Chrome do login em andamento (as esperas acabam na hora)."""
        self._parar.set()
        chrome = self._chrome
        if chrome:
            threading.Thread(target=chrome.fechar, daemon=True).start()

    def esperar_parar(self, timeout: float = 15):
        if self._thread:
            self._thread.join(timeout)

    def espera(self, cert_id: int, n: int) -> tuple[float, str] | None:
        """(até quando, por quê) se a sessão (ou o certificado todo) está esperando depois de uma falha."""
        agora = time.time()
        for chave in (cert_id, (cert_id, n)):
            if self._proxima.get(chave, 0) > agora:
                return self._proxima[chave], self._erros.get(chave, "")
        return None

    # ── eventos ──
    def _evento(self, tipo: str, texto: str, extra: dict | None = None):
        try:
            self._eventos(tipo, texto, extra or {})
        except Exception:
            pass

    def _log(self, texto: str):
        self._evento("log", texto)

    def _etapa(self, texto: str):
        self._evento("etapa", texto)

    def _checar(self):
        if self._parar.is_set():
            raise Parado("parado")

    def _dormir(self, s: float):
        if self._parar.wait(s):
            raise Parado("parado")

    # ── laço ──
    def _rodar(self):
        motivo = "Login automático parado."
        try:
            self.politica.devolver()                 # sobra de um login interrompido
            self._log("Login automático iniciado.")
            while True:
                self._checar()
                if not self._pode_logar():
                    self._etapa("Esperando o login manual em andamento terminar...")
                    self._dormir(5)
                    continue
                dados = self.api.sessions()
                fila = self._pendentes(dados)
                if not fila:
                    espera = self._espera_ate_proxima(dados)
                    self._etapa(f"Nada para logar agora. Confere de novo às "
                                f"{datetime.fromtimestamp(time.time() + espera):%H:%M:%S}.")
                    self._dormir(espera)
                    continue
                cert, n = fila[0]
                ultima_do_cert = not any(c["id"] == cert["id"] for c, _ in fila[1:])
                try:
                    self._uma(cert, n)
                    if ultima_do_cert:
                        self._conferir_certificado(cert)   # só se logou alguma
                except SemSessaoGoogle as e:
                    self._log(f"⏸ {e} Tento de novo em {SEM_GOOGLE_PAUSA_S}s.")
                    self._etapa(f"Sem sessão Google livre. Tento de novo em {SEM_GOOGLE_PAUSA_S}s.")
                    self._dormir(SEM_GOOGLE_PAUSA_S)
                    continue
                self._dormir(PAUSA_ENTRE_LOGINS_S)
        except Parado:
            pass
        except ErroConfiguracao as e:
            motivo = f"Login automático parado: {e}"
            self._log(f"✗ {e}")
        except self._fatais as e:          # noqa: B030 (tupla de classes vinda do app)
            motivo = f"Login automático parado: {e}"
            self._log(f"✗ {e}")
        except Exception as e:
            motivo = f"Login automático parado por um erro inesperado: {e}"
            self._log(f"✗ erro inesperado: {e!r}")
        finally:
            self.alvo, self.logando = None, False
            if self._chrome:
                self._chrome.fechar()
                self._chrome = None
            try:
                self.politica.devolver()
            except Exception as e:
                self._log(f"⚠ não consegui apagar a política do Chrome: {e}")
            self._log(motivo)
            self._evento("fim", motivo)

    def _pendentes(self, dados: dict) -> list[tuple]:
        """Sessões inativas ou sem login dos certificados escolhidos, fora das que estão esperando
        depois de uma falha. Ordem: certificado 1 (sessão 1, 2...), depois o 2..."""
        agora, fila = time.time(), []
        for bloco in dados.get("certificados", []):
            cert = bloco["certificado"]
            if self.certificados is not None and cert["id"] not in self.certificados:
                continue
            if self._proxima.get(cert["id"], 0) > agora:
                continue
            for s in bloco["sessoes"]:
                if s["status"] in ("inactive", "sem_login") and self._proxima.get((cert["id"], s["sessao"]), 0) <= agora:
                    fila.append((cert, s["sessao"]))
        return fila

    def _espera_ate_proxima(self, dados: dict) -> float:
        """Sem nada para logar: espera o intervalo normal, ou menos se uma sessão sai da espera antes."""
        agora = time.time()
        futuras = [q for q in self._proxima.values() if q > agora]
        return max(5.0, min([INTERVALO_RODADA_S] + [q - agora + 1 for q in futuras]))

    def _registrar_falha(self, cert: dict, n: int, erro: Falha):
        chave = (cert["id"], n)
        self._falhas[chave] = self._falhas.get(chave, 0) + 1
        espera = ESPERAS_FALHA_S[min(self._falhas[chave], len(ESPERAS_FALHA_S)) - 1]
        if erro.pausa_certificado:
            espera = PAUSA_CERTIFICADO_S
            chave = cert["id"]
        self._proxima[chave] = time.time() + espera
        self._erros[chave] = str(erro)
        self.contagem["falhas"] += 1
        quem = f"{cert['id']}. {cert['nome']}" + ("" if erro.pausa_certificado else f" · sessão {n}")
        quando = datetime.fromtimestamp(time.time() + espera)
        self._log(f"✗ {cert['id']}. {cert['nome']} · sessão {n}: {erro} — {quem} tenta de novo às {quando:%H:%M}.")
        self._evento("falha", str(erro), {"cert": cert["id"], "sessao": n, "etapa": erro.etapa})

    # ── certificado do Windows ──
    def _certificado_windows(self, cert: dict) -> dict:
        lidos_em, lista = self._cert_windows
        if time.time() - lidos_em > CACHE_CERTIFICADOS_S or not lista:
            lista = certificados_windows()
            self._cert_windows = (time.time(), lista)
        return escolher_certificado(cert["cnpj"], lista)

    # ── uma sessão ──
    def _uma(self, cert: dict, n: int):
        nome = f"{cert['id']}. {cert['nome']} · sessão {n}"
        self.logando = True                          # o login manual espera (a política vale para todo Chrome)
        self.alvo = (cert["id"], n)
        self._evento("alvo", nome, {"cert": cert["id"], "sessao": n})
        reserva = None
        try:
            cw = self._certificado_windows(cert)
            self._etapa(f"{nome}: reservando uma sessão Google...")
            reserva = self._reservar_google()
            self._log(f"→ {nome}: sessão Google {reserva['sessao']} · certificado '{cw['cn']}' ({cw.get('emissor_cn')})")
            dados = self._logar(cert, n, cw, reserva, nome)
            self._etapa(f"{nome}: enviando para a API (a API testa a sessão)...")
            res = self.api.enviar_login(cert["id"], n, dados)
            if not res.get("ativa"):
                raise Falha(f"a API recebeu o login, mas não conseguiu usar a sessão: {res.get('motivo')}", "api")
            self._falhas.pop((cert["id"], n), None)
            self.contagem["sucessos"] += 1
            self._log(f"✓ {nome}: ATIVA na API (sessão Google {reserva['sessao']}).")
            self._logadas.setdefault(cert["id"], set()).add(n)
            self._evento("sucesso", nome, {"cert": cert["id"], "sessao": n})
        except (Parado, SemSessaoGoogle, ErroConfiguracao):
            raise
        except self._fatais:
            raise
        except Exception as e:                       # Falha, ou erro da API, do Chrome, de rede...
            if self._parar.is_set():
                raise Parado("parado") from None     # o Parar fechou o Chrome no meio: não é falha
            self._print_erro(cert, n, e)
            self._registrar_falha(cert, n, e if isinstance(e, Falha) else Falha(str(e) or repr(e), "erro"))
        finally:
            if self._chrome:
                self._chrome.fechar()
                self._chrome = None
            self.logando = False
            self.politica.devolver()
            if reserva:
                try:
                    self.api.google_concluir(reserva["token"], {})
                except Exception as e:
                    self._log(f"⚠ não consegui devolver a sessão Google {reserva.get('sessao')}: {e} "
                              f"(ela volta sozinha quando a reserva vencer)")
            self.alvo = None

    def _print_erro(self, cert: dict, n: int, erro: Exception):
        chrome = self._chrome
        if not chrome or not chrome.s:
            return
        arquivo = self.pasta / "erros" / f"{datetime.now():%Y%m%d_%H%M%S}_{cert['id']}_{n}.png"
        if chrome.print_tela(arquivo):
            self._log(f"   print da tela: {arquivo}")

    def _reservar_google(self) -> dict:
        try:
            return self.api.google_reservar(self.cliente, DURACAO_RESERVA_GOOGLE, ESPERA_GOOGLE_LIVRE_S)
        except Exception as e:
            if getattr(e, "status", None) == 409:
                raise SemSessaoGoogle(f"Nenhuma sessão Google livre ({e}).") from None
            raise

    def _logar(self, cert: dict, n: int, cw: dict, reserva: dict, nome: str) -> dict:
        """Chrome com a sessão Google → Entrar com gov.br → Seu certificado digital → portal logado."""
        self.politica.aplicar(filtro_politica(cw))
        self.logando = True
        chrome = self._chrome = ChromeAutomatico(self.perfis_dir, reserva.get("user_agent"))
        self._etapa(f"{nome}: abrindo o Chrome com a sessão Google {reserva['sessao']}...")
        chrome.abrir()
        self._checar()
        s = chrome.conectar()
        scripts = []
        recusados = injetar_sessao(s, reserva, scripts)
        if recusados:
            self._log(f"   {recusados} cookie(s) da sessão Google recusado(s) pelo Chrome")
        s.chamar("Page.navigate", {"url": reserva.get("url") or URL_PORTAL})

        # 1. Página inicial do portal → "Entrar com gov.br"
        self._etapa(f"{nome}: esperando o botão 'Entrar com gov.br'...")
        botao = self._esperar(lambda: chrome.achar(RE_ENTRAR_GOV), ESPERA_PORTAL_S)
        if not botao:
            if no_sso(chrome.url()):
                botao = None                           # o portal já mandou para o SSO
            else:
                raise Falha(f"o botão 'Entrar com gov.br' não apareceu ({chrome.url() or 'página em branco'})", "portal")
        self._tirar_scripts(s, scripts)
        if botao:
            self._etapa(f"{nome}: clicando em 'Entrar com gov.br'...")
            time.sleep(random.uniform(0.8, 1.8))
            chrome.clicar(botao)

        # 2. SSO gov.br → "Seu certificado digital"
        self._etapa(f"{nome}: esperando o gov.br ('Seu certificado digital')...")

        def botao_certificado():
            if not no_sso(chrome.seguir_aba(no_sso)):
                return None
            return chrome.achar(RE_CERTIFICADO, ["login-certificate"])
        botao = self._esperar(botao_certificado, ESPERA_SSO_S)
        if not botao:
            raise Falha(f"o gov.br não mostrou 'Seu certificado digital' ({chrome.url() or 'sem página'})", "sso")
        time.sleep(random.uniform(0.8, 1.8))
        self._etapa(f"{nome}: clicando em 'Seu certificado digital' (o certificado é escolhido sozinho)...")
        chrome.clicar(botao)

        # 3. Certificado → de volta ao portal
        self._esperar_portal(chrome, nome)
        self.politica.devolver()                     # o certificado já foi escolhido: tira a política já

        # 4. Minhas Autorizações de Acesso → captura
        self._etapa(f"{nome}: abrindo 'Minhas Autorizações de Acesso'...")
        chrome.seguir_aba(no_portal)
        chrome.s.chamar("Page.navigate", {"url": self.url_autorizacoes})

        def autorizacoes():
            url = chrome.url()
            if no_sso(url) and "certificado" not in url:
                raise Falha("o portal mandou de volta para o login do gov.br (o login não ficou)", "autorizacoes")
            try:
                return "Minhas Autoriza" in (chrome.avaliar("document.body ? document.body.innerText : ''") or "")
            except Exception:
                return False
        if not self._esperar(autorizacoes, ESPERA_AUTORIZACOES_S):
            raise Falha("a página 'Minhas Autorizações de Acesso' não abriu", "autorizacoes")
        time.sleep(1.5)                              # a tabela termina de montar

        self._etapa(f"{nome}: capturando a sessão...")
        dados = self.capturar_login(chrome)
        titular = dados.get("titular_cnpj")
        if titular and titular != so_digitos(cert["cnpj"]):
            raise Falha(f"o login entrou com o CNPJ {titular}, não com o de {cert['nome']} ({cert['cnpj']}): "
                        f"a seleção do certificado pegou o errado. Nada foi enviado.", "cnpj", pausa_certificado=True)
        if not titular:
            self._log("   aviso: não li o CNPJ no cabeçalho da página; enviando mesmo assim")
        return dados

    @staticmethod
    def _tirar_scripts(s: CdpSessao, scripts: list):
        """O storage da sessão Google só vale na primeira página: depois do login o portal grava o dele
        (o script não pode reescrever o storage quando o gov.br devolver para o portal)."""
        for ident in scripts:
            try:
                s.chamar("Page.removeScriptToEvaluateOnNewDocument", {"identifier": ident})
            except Exception:
                pass

    def _esperar_portal(self, chrome: ChromeAutomatico, nome: str):
        """Depois do clique no certificado: espera voltar ao portal. No caminho pode ter um hCaptcha
        (espera alguém resolver), o "Autorizar" do gov.br (clica) ou uma mensagem de erro (falha)."""
        fim = time.time() + ESPERA_CERTIFICADO_S
        captcha_desde, autorizou = None, False
        while time.time() < fim:
            self._checar()
            url = chrome.seguir_aba(no_portal)
            if no_portal(url):
                return
            if no_sso(url):
                try:
                    situacao = json.loads(chrome.avaliar(JS_SITUACAO_SSO) or "{}")
                except Exception:
                    situacao = {}                    # janela do certificado aberta / página trocando
                if situacao.get("captcha"):
                    if not self.espera_captcha_s:
                        raise Falha("o gov.br pediu um hCaptcha", "captcha")
                    if captcha_desde is None:
                        captcha_desde = time.time()
                        fim = max(fim, time.time() + self.espera_captcha_s)
                        self._log(f"   hCaptcha na tela: resolva no Chrome do login automático "
                                  f"(espero até {self.espera_captcha_s}s)")
                        self._etapa(f"{nome}: hCaptcha na tela — resolva no Chrome (até {self.espera_captcha_s}s)")
                elif situacao.get("erro") and "certificado" in url:
                    raise Falha(f"o gov.br recusou o certificado: {situacao['erro'][:200]}", "certificado")
                if not autorizou:
                    autorizar = chrome.achar(RE_AUTORIZAR)
                    if autorizar:
                        autorizou = True
                        self._log("   gov.br pediu autorização de uso dos dados: clicando em 'Autorizar'")
                        chrome.clicar(autorizar)
            time.sleep(1.5)
        url = chrome.url()
        if captcha_desde:
            raise Falha("o hCaptcha não foi resolvido a tempo", "captcha")
        if no_sso(url):
            raise Falha("o gov.br não voltou para o portal depois do certificado. A janela 'Selecione um certificado' "
                        "pode ter ficado aberta: a seleção automática não funcionou (confira chrome://policy, "
                        "AutoSelectCertificateForUrls)", "certificado")
        raise Falha(f"depois do certificado a página foi para {url or '(nenhuma)'}", "certificado")

    def _esperar(self, condicao, timeout: float, intervalo: float = 1.0):
        fim = time.time() + timeout
        while time.time() < fim:
            self._checar()
            try:
                r = condicao()
            except (Falha, Parado):
                raise
            except Exception:
                r = None
            if r:
                return r
            if self._chrome and self._chrome.abas() is None:
                raise Falha("o Chrome do login automático foi fechado", "chrome")
            time.sleep(intervalo)
        return None

    def _conferir_certificado(self, cert: dict):
        """Depois de logar as pendentes de um certificado, confere todas as dele: um login novo pode
        derrubar outra sessão do mesmo certificado. Se derrubou, o certificado espera antes de continuar
        (senão o robô ficaria logando uma e derrubando outra)."""
        logadas = self._logadas.pop(cert["id"], set())
        if not logadas:
            return
        self._etapa(f"Conferindo as sessões de {cert['id']}. {cert['nome']}...")
        try:
            r = self.api.verificar_certificado(cert["id"])
        except self._fatais:
            raise
        except Exception as e:
            self._log(f"⚠ conferência de {cert['nome']} falhou: {e}")
            return
        caidas = sorted(s["sessao"] for s in r.get("sessoes") or []
                        if s["sessao"] in logadas and s.get("status") == "inactive")
        if caidas:
            self._proxima[cert["id"]] = time.time() + PAUSA_CERTIFICADO_S
            self._erros[cert["id"]] = f"sessões {', '.join(map(str, caidas))} caíram logo depois do login"
            self._log(f"⚠ {cert['id']}. {cert['nome']}: a(s) sessão(ões) {', '.join(map(str, caidas))}, logada(s) agora "
                      f"há pouco, já caíram (um login novo derruba outro?). O certificado espera "
                      f"{PAUSA_CERTIFICADO_S // 60} min antes de logar de novo.")
        else:
            self._log(f"✓ {cert['id']}. {cert['nome']}: conferido, as sessões logadas continuam ativas.")
