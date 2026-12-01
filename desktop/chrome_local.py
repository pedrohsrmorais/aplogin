"""
chrome_local.py
===============
Chrome da máquina do operador, controlado pelo DevTools Protocol (CDP): usado pelo app desktop
(receita_app.py) e pelo login automático (login_automatico.py).

  ChromeLocal          Chrome com perfil limpo e porta de debug própria
  CdpSessao / cdp      conversa com uma aba (websocket)
  injetar_sessao       põe cookies + localStorage/sessionStorage de uma sessão da API no Chrome
  capturar_pagina      lê cookies + storage + user agent da aba (o formato que a API recebe)

Sem nada de interface aqui: só Chrome e CDP.
"""

import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import requests
import websocket

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
]

CAMPOS_COOKIE = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")


def encontrar_chrome() -> str:
    caminho = os.environ.get("CHROME_PATH")          # para testes / instalações fora do padrão
    if caminho and os.path.exists(caminho):
        return caminho
    for caminho in CHROME_PATHS:
        if os.path.exists(caminho):
            return caminho
    raise RuntimeError("Google Chrome não encontrado. Instale o Chrome e tente de novo.")


def cdp_http(porta: int, caminho: str, timeout: float = 2):
    return requests.get(f"http://127.0.0.1:{porta}{caminho}", timeout=timeout).json()


class CdpSessao:
    """Uma conexão CDP (websocket) com uma aba, para várias chamadas seguidas."""

    def __init__(self, ws_url: str, timeout: float = 15):
        self.ws  = websocket.create_connection(ws_url, timeout=timeout, suppress_origin=True)
        self.seq = 0

    def chamar(self, metodo: str, params: dict | None = None) -> dict:
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": metodo, "params": params or {}}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.seq:      # eventos e respostas antigas são ignorados
                if "error" in msg:
                    raise RuntimeError(f"CDP {metodo}: {msg['error'].get('message')}")
                return msg.get("result", {})

    def avaliar(self, expressao: str):
        r = self.chamar("Runtime.evaluate", {"expression": expressao, "returnByValue": True})
        return r.get("result", {}).get("value")

    def fechar(self):
        try:
            self.ws.close()
        except Exception:
            pass


def cdp(ws_url: str, metodo: str, params: dict | None = None, timeout: float = 15) -> dict:
    """Uma chamada CDP avulsa numa aba do Chrome."""
    s = CdpSessao(ws_url, timeout)
    try:
        return s.chamar(metodo, params)
    finally:
        s.fechar()


def avaliar(ws_url: str, expressao: str, timeout: float = 15):
    r = cdp(ws_url, "Runtime.evaluate", {"expression": expressao, "returnByValue": True}, timeout)
    return r.get("result", {}).get("value")


def fechar_chrome_debug(porta: int):
    """Fecha o Chrome que estiver nesta porta de debug (o aberto antes pelo app)."""
    try:
        ws = cdp_http(porta, "/json/version").get("webSocketDebuggerUrl")
        if ws:
            cdp(ws, "Browser.close", timeout=5)
            time.sleep(1.5)
    except Exception:
        pass


class ChromeLocal:
    """Chrome com perfil limpo e porta de debug própria."""

    args_extras: list[str] = []          # ex.: ["--headless=new"] nos testes (CHROME_ARGS_EXTRAS)

    def __init__(self, porta: int, perfil: Path, url_inicial: str, user_agent: str | None = None):
        self.porta, self.perfil, self.url_inicial = porta, perfil, url_inicial
        self.user_agent = user_agent
        self.processo   = None

    def abrir(self):
        fechar_chrome_debug(self.porta)
        if self.perfil.exists():
            shutil.rmtree(self.perfil, ignore_errors=True)
        extras = [f"--user-agent={self.user_agent}"] if self.user_agent else []
        extras += self.args_extras + shlex.split(os.environ.get("CHROME_ARGS_EXTRAS", ""))
        self.processo = subprocess.Popen(
            [encontrar_chrome(), self.url_inicial,
             f"--remote-debugging-port={self.porta}", f"--user-data-dir={self.perfil}",
             "--no-first-run", "--no-default-browser-check", "--disable-extensions",
             "--start-maximized", "--remote-allow-origins=*", *extras],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            if self.abas():
                return
            time.sleep(0.5)
        raise RuntimeError("O Chrome não respondeu na porta de debug.")

    def abas(self) -> list[dict] | None:
        """Abas abertas; None = Chrome fechado."""
        try:
            return [a for a in cdp_http(self.porta, "/json") if a.get("type") == "page"]
        except Exception:
            return None

    def fechar(self):
        fechar_chrome_debug(self.porta)
        if self.processo and self.processo.poll() is None:
            self.processo.terminate()


def script_storage(origin: str, local: dict, sessao: dict) -> str:
    """Roda antes do JS da página: devolve o localStorage/sessionStorage da sessão."""
    return (
        "(() => { const origem = %s, local = %s, sessao = %s;"
        " if (location.origin !== origem) return;"
        " for (const [k, v] of Object.entries(local)) localStorage.setItem(k, v);"
        " for (const [k, v] of Object.entries(sessao))"
        "   if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })();"
        % (json.dumps(origin), json.dumps(local), json.dumps(sessao))
    )


def injetar_sessao(s: CdpSessao, cred: dict, scripts: list | None = None) -> int:
    """Põe no Chrome os cookies e o storage de uma sessão da API (reserva de certificado ou Google).
    O storage entra por um script que roda antes da página: a conexão `s` precisa ficar aberta até a
    página montar (o id do script vai para `scripts`, para tirar depois). Retorna quantos cookies o
    Chrome recusou."""
    recusados = 0
    for c in cred.get("cookies") or []:
        param = {k: c[k] for k in ("name", "value", "domain", "path", "secure", "httpOnly") if k in c}
        if c.get("sameSite") in ("Strict", "Lax", "None"):
            param["sameSite"] = c["sameSite"]
        if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0:
            param["expires"] = c["expires"]
        try:
            if not s.chamar("Network.setCookie", param).get("success", True):
                recusados += 1
        except RuntimeError:
            recusados += 1
    if cred.get("origin") and (cred.get("local_storage") or cred.get("session_storage")):
        s.chamar("Page.enable")   # sem isto o Chrome aceita o script mas não o executa
        r = s.chamar("Page.addScriptToEvaluateOnNewDocument", {"source": script_storage(
            cred["origin"], cred.get("local_storage") or {}, cred.get("session_storage") or {})})
        if scripts is not None and r.get("identifier"):
            scripts.append(r["identifier"])
    return recusados


def capturar_pagina(ws_url: str, dominio_cookies: str | None = None) -> dict:
    """Cookies do navegador (só os de `dominio_cookies`, se dado) + storage da página + user agent,
    no formato que a API recebe. Leva também o texto da página em "texto" (quem chama tira)."""
    cookies = cdp(ws_url, "Network.getAllCookies").get("cookies", [])
    if dominio_cookies:
        cookies = [c for c in cookies if str(c.get("domain", "")).lstrip(".").endswith(dominio_cookies)]
    pagina = json.loads(avaliar(ws_url, """JSON.stringify({
        origin: location.origin, url: location.href, ua: navigator.userAgent,
        local: Object.assign({}, localStorage), sessao: Object.assign({}, sessionStorage),
        texto: document.body ? document.body.innerText : ''})"""))
    return {
        "cookies":         [{k: c.get(k) for k in CAMPOS_COOKIE} for c in cookies],
        "origin":          pagina["origin"],
        "url":             pagina["url"],
        "user_agent":      pagina["ua"],
        "local_storage":   pagina["local"],
        "session_storage": pagina["sessao"],
        "texto":           pagina["texto"],
    }
