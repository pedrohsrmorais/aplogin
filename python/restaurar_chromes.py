"""
restaurar_chromes.py
====================
Para cada session ATIVA, abre o Chrome do certificado (porta/perfil próprios),
coloca os cookies da session, entra no portal eCAC e confere o titular. Se o
portal aceitou, o Chrome fica aberto (a API dá F5 nele a cada 5 min); se não
aceitou, a session é marcada inativa e esse Chrome é fechado.

Não mexe nos Chromes que já estão abertos nem no estado global do captura_manual
(pode rodar enquanto o painel tem um login em andamento).

Uso:
    python restaurar_chromes.py            # todas as sessions ativas
    python restaurar_chromes.py 1 3 7      # só estas
"""

import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import captura_manual as captura
import chrome_perfis

HOST       = "cav.receita.fazenda.gov.br"
URL_PORTAL = f"https://{HOST}/ecac/"
RE_TITULAR = captura.RE_TITULAR
SAMESITE   = {"Strict", "Lax", "None"}


def _cookies_cdp(cookies: list[dict]) -> list[dict]:
    agora, saida = time.time(), []
    for c in cookies or []:
        item = {
            "name": c["nome"], "value": c["valor"], "domain": c["dominio"],
            "path": c.get("path") or "/",
            "httpOnly": bool(c.get("http_only")), "secure": bool(c.get("secure")),
        }
        if c.get("samesite") in SAMESITE and (c["samesite"] != "None" or item["secure"]):
            item["sameSite"] = c["samesite"]
        if c.get("expira"):
            try:
                exp = datetime.fromisoformat(c["expira"].replace("Z", "+00:00")).timestamp()
            except ValueError:
                exp = None
            if exp is not None:
                if exp <= agora:
                    continue          # cookie já vencido: não adianta injetar
                item["expires"] = exp
        saida.append(item)
    return saida


def _no_portal(url: str) -> bool:
    u = urlparse(url or "")
    return u.hostname == HOST and u.path.lower().startswith("/ecac")


def _ler_pagina(ws_url: str) -> tuple[str, str]:
    r = chrome_perfis.cdp(ws_url, "Runtime.evaluate", {
        "expression": "location.href + '\\n' + (document.body ? document.body.innerText : '')",
        "returnByValue": True,
    })
    url, _, texto = str(r.get("result", {}).get("value", "")).partition("\n")
    return url, texto


def _aguardar_chrome(session_id: int, limite_s: int = 30) -> list[dict]:
    for _ in range(limite_s):
        paginas = chrome_perfis.abas(session_id)
        if paginas:
            return paginas
        time.sleep(1)
    raise RuntimeError(f"o Chrome não respondeu na porta {chrome_perfis.porta(session_id)} em {limite_s}s")


def restaurar(session_id: int) -> dict:
    """Abre/confere o Chrome de uma session. Retorna {id, nome, resultado, detalhe}.
    resultado: ja_aberto | viva | expirada | titular_diferente | indefinido | ignorada | erro"""
    data = captura.ler_session(session_id)
    base = {"id": session_id, "nome": data.get("nome")}

    if data.get("status") != "active" or not data.get("cookies"):
        return {**base, "resultado": "ignorada", "detalhe": "session inativa ou sem cookies"}

    if chrome_perfis.porta_aberta(session_id):
        paginas = chrome_perfis.abas(session_id)
        url = paginas[0]["url"] if paginas else "?"
        return {**base, "resultado": "ja_aberto", "detalhe": f"Chrome já aberto em {url}"}

    chrome = captura.encontrar_chrome()
    if not chrome:
        return {**base, "resultado": "erro", "detalhe": "Chrome não encontrado"}

    shutil.rmtree(chrome_perfis.perfil(session_id), ignore_errors=True)
    subprocess.Popen([chrome, "about:blank", *chrome_perfis.flags(session_id)],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        aba = _aguardar_chrome(session_id)[0]["webSocketDebuggerUrl"]

        cookies = _cookies_cdp(data["cookies"])
        try:
            chrome_perfis.cdp(aba, "Network.setCookies", {"cookies": cookies})
        except RuntimeError:
            # um cookie inválido derruba o lote inteiro: injeta um a um
            for c in cookies:
                try:
                    chrome_perfis.cdp(aba, "Network.setCookie", c)
                except RuntimeError:
                    pass

        chrome_perfis.cdp(aba, "Page.navigate", {"url": URL_PORTAL})
        time.sleep(8)

        url, texto, titular = "", "", None
        for _ in range(4):
            paginas = chrome_perfis.abas(session_id)
            aba = paginas[0]["webSocketDebuggerUrl"] if paginas else aba
            url, texto = _ler_pagina(aba)
            titular = RE_TITULAR.search(texto)
            if titular or not _no_portal(url):
                break
            time.sleep(3)
    except Exception as e:
        chrome_perfis.fechar(session_id)
        return {**base, "resultado": "erro", "detalhe": str(e)}

    if not _no_portal(url):
        chrome_perfis.fechar(session_id)
        captura.marcar_inativa(session_id, f"Sessão expirada no eCAC (o portal mandou para {url})")
        return {**base, "resultado": "expirada", "detalhe": f"portal redirecionou para {url}"}

    if not titular:
        return {**base, "resultado": "indefinido", "detalhe": "portal aberto, mas sem 'Titular' na página (Chrome mantido)"}

    cnpj, nome = captura.so_digitos(titular.group(1)), titular.group(2).strip()
    esperado = captura.so_digitos(data.get("cnpj"))
    if esperado and cnpj != esperado:
        chrome_perfis.fechar(session_id)
        captura.marcar_inativa(
            session_id,
            f"Titular logado é {nome} ({captura.formatar_cnpj(cnpj)}), não o CNPJ {captura.formatar_cnpj(esperado)} desta session")
        return {**base, "resultado": "titular_diferente", "detalhe": f"{captura.formatar_cnpj(cnpj)} - {nome}"}

    captura.atualizar_session(session_id, last_verified_at=captura.agora_iso(), indisponivel=None, error_message=None)
    return {**base, "resultado": "viva", "detalhe": f"titular {captura.formatar_cnpj(cnpj)} — Chrome aberto na porta {chrome_perfis.porta(session_id)}"}


def restaurar_ativos(ids: list[int] | None = None, ao_progredir=print) -> list[dict]:
    if ids is None:
        ids = sorted(d["id"] for p in captura.SESSIONS_DIR.glob("*.json")
                     if (d := captura.ler_session(int(p.stem))) and d.get("status") == "active")
    resultados = []
    for sid in ids:
        ao_progredir(f"[{len(resultados) + 1}/{len(ids)}] Session {sid}: abrindo o Chrome...")
        r = restaurar(sid)
        resultados.append(r)
        ao_progredir(f"    {r['nome']}: {r['resultado']} — {r['detalhe']}")
    return resultados


if __name__ == "__main__":
    escolhidos = [int(a) for a in sys.argv[1:] if a.isdigit()] or None
    restaurar_ativos(escolhidos)
