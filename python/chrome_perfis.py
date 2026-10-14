"""
chrome_perfis.py
================
Um Chrome por certificado: cada session tem a sua porta CDP e o seu perfil, para
todos ficarem abertos ao mesmo tempo (a API dá F5 em cada um a cada 5 min).

    session 1 → porta 9223 · python/_chrome_perfis/session_1
    session 2 → porta 9224 · python/_chrome_perfis/session_2
    ...

Abrir o login de um certificado fecha só o Chrome DAQUELE certificado.
"""

import json
import re
import socket
import subprocess
import urllib.request
from pathlib import Path

PORTA_BASE = 9222
PERFIS_DIR = Path(__file__).parent / "_chrome_perfis"


def porta(session_id) -> int:
    return PORTA_BASE + int(session_id)


def cdp_url(session_id) -> str:
    return f"http://127.0.0.1:{porta(session_id)}"


def perfil(session_id) -> str:
    return str(PERFIS_DIR / f"session_{int(session_id)}")


def flags(session_id) -> list[str]:
    return [
        f"--remote-debugging-port={porta(session_id)}",
        f"--user-data-dir={perfil(session_id)}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-popup-blocking",
        "--start-maximized",
        "--remote-allow-origins=*",
    ]


def _pids_do_perfil(dir_perfil: str) -> list[int]:
    """PIDs dos chrome.exe abertos com este --user-data-dir (e só ele: session_1 ≠ session_10)."""
    alvo = re.escape(dir_perfil) + r'(\"|\s|$)'
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          f"Where-Object {{ $_.CommandLine -match '{alvo}' }} | ForEach-Object {{ $_.ProcessId }}")
    saida = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True).stdout
    return [int(x) for x in saida.split() if x.isdigit()]


def fechar(session_id) -> int:
    """Fecha o Chrome deste certificado (e os processos filhos). Retorna quantos PIDs encerrou."""
    pids = _pids_do_perfil(perfil(session_id))
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
    return len(pids)


def aberto(session_id) -> bool:
    try:
        with urllib.request.urlopen(f"{cdp_url(session_id)}/json/version", timeout=2):
            return True
    except Exception:
        return False


def porta_aberta(session_id, timeout: float = 0.25) -> bool:
    """Teste rápido (sem HTTP) para usar no refresh do painel."""
    try:
        with socket.create_connection(("127.0.0.1", porta(session_id)), timeout=timeout):
            return True
    except OSError:
        return False


def processos_do_certificado(session_id) -> list[dict]:
    """chrome.exe deste certificado com a sessão do Windows em que rodam (SessionId)."""
    alvo = re.escape(perfil(session_id)) + r'(\"|\s|$)'
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
          f"Where-Object {{ $_.CommandLine -match '{alvo}' }} | "
          "ForEach-Object { \"$($_.ProcessId),$($_.SessionId)\" }")
    saida = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True).stdout
    procs = []
    for linha in saida.split():
        pid, _, sessao = linha.partition(",")
        if pid.isdigit() and sessao.isdigit():
            procs.append({"pid": int(pid), "sessao_windows": int(sessao)})
    return procs


def abas(session_id) -> list[dict]:
    """Abas (type=page) do Chrome do certificado; [] se ele não está aberto."""
    try:
        with urllib.request.urlopen(f"{cdp_url(session_id)}/json", timeout=3) as r:
            return [a for a in json.loads(r.read()) if a.get("type") == "page"]
    except Exception:
        return []


def cdp(ws_url: str, metodo: str, params: dict | None = None, timeout: float = 30):
    """Uma chamada CDP numa aba (por websocket). Levanta RuntimeError se o Chrome recusar."""
    import websocket
    ws = websocket.create_connection(ws_url, timeout=timeout)
    try:
        ws.send(json.dumps({"id": 1, "method": metodo, "params": params or {}}))
        while True:
            msg = json.loads(ws.recv())
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(f"CDP {metodo}: {msg['error'].get('message')}")
                return msg.get("result", {})
    finally:
        ws.close()
