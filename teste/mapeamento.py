"""
mapeamento.py
=============
Abre o Chrome na página de login do eCAC, aguarda você navegar até
a tela desejada, e ao pressionar ENTER extrai o mapa completo da página
(DOM, iframes, forms, captcha, targets CDP) salvando em mapeamento.json.

Uso:
    python teste/mapeamento.py
"""

import json
import os
import shutil
import subprocess
import time
import urllib.request

import websocket

# =============================================================================
# CONFIGURAÇÃO
# =============================================================================

CDP_PORT  = 9222
CDP_URL   = f"http://localhost:{CDP_PORT}"
URL_LOGIN = "https://cav.receita.fazenda.gov.br/autenticacao/login"

BASE_DIR         = os.path.dirname(os.path.abspath(__file__))
OUTPUT_JSON      = os.path.join(BASE_DIR, "mapeamento.json")
CHROME_USER_DATA = os.path.join(BASE_DIR, "_chrome_debug_profile")

CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
    "/usr/bin/google-chrome",
    "/usr/bin/chromium-browser",
    "/usr/bin/chromium",
]


# =============================================================================
# Helpers
# =============================================================================

def encontrar_chrome() -> str:
    for p in CHROME_PATHS:
        if os.path.exists(p):
            return p
    raise RuntimeError("Chrome não encontrado em nenhum caminho padrão.")


def abrir_chrome():
    print("[1] Encerrando instâncias anteriores do Chrome...")
    subprocess.run("taskkill /F /IM chrome.exe", shell=True, capture_output=True)
    subprocess.run("pkill -f 'Google Chrome'",   shell=True, capture_output=True)
    subprocess.run("pkill -f chromium",          shell=True, capture_output=True)
    time.sleep(2)

    if os.path.isdir(CHROME_USER_DATA):
        shutil.rmtree(CHROME_USER_DATA, ignore_errors=True)

    chrome = encontrar_chrome()
    print(f"[2] Abrindo Chrome: {chrome}")
    subprocess.Popen([
        chrome,
        URL_LOGIN,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={CHROME_USER_DATA}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-popup-blocking",
        "--start-maximized",
        "--remote-allow-origins=*",
    ])

    print("[3] Aguardando porta CDP subir...", end="", flush=True)
    for _ in range(20):
        try:
            with urllib.request.urlopen(f"{CDP_URL}/json", timeout=2) as r:
                json.loads(r.read())
            print(" OK")
            return
        except Exception:
            print(".", end="", flush=True)
            time.sleep(1)
    raise RuntimeError("CDP não respondeu após 20s — verifique se o Chrome abriu corretamente.")


def aguardar_enter():
    print()
    print("=" * 60)
    print("  Navegue até a tela que deseja mapear.")
    print("  Quando estiver pronto, volte aqui e pressione ENTER.")
    print("=" * 60)
    input("\n  >>> Pressione ENTER para extrair o mapeamento... ")
    print()


def extrair_dom(ws_url: str) -> dict:
    """Extrai DOM completo da aba principal via CDP."""
    js = r"""
    (function() {
        var info = {
            url: window.location.href,
            title: document.title,
            iframes: [],
            forms: [],
            hcaptcha_widgets: [],
            botoes_gov: [],
            campos_ocultos: [],
            todos_inputs: [],
        };

        document.querySelectorAll('iframe').forEach(function(f, i) {
            info.iframes.push({
                index: i,
                id: f.id || null,
                name: f.name || null,
                src: f.src || null,
                width: f.width || null,
                height: f.height || null,
            });
        });

        document.querySelectorAll('form').forEach(function(f, i) {
            var campos = [];
            f.querySelectorAll('input,textarea,select,button').forEach(function(c) {
                campos.push({
                    tag: c.tagName,
                    type: c.type || null,
                    name: c.name || null,
                    id: c.id || null,
                    value: c.value ? c.value.substring(0, 80) : '',
                    onclick: c.getAttribute('onclick'),
                    src: c.src || null,
                    alt: c.alt || null,
                });
            });
            info.forms.push({
                index: i,
                id: f.id || null,
                action: f.action || null,
                method: f.method || null,
                campos: campos,
            });
        });

        document.querySelectorAll('[data-sitekey],[class*="hcaptcha"],[class*="h-captcha"]').forEach(function(el) {
            info.hcaptcha_widgets.push({
                tag: el.tagName,
                id: el.id || null,
                class: el.className || null,
                sitekey: el.getAttribute('data-sitekey'),
                callback: el.getAttribute('data-callback'),
                src: el.src || null,
            });
        });

        document.querySelectorAll('[onclick*="validarHcaptcha"],[onclick*="govBr"],[onclick*="submitGovBr"]').forEach(function(el) {
            info.botoes_gov.push({
                tag: el.tagName,
                type: el.type || null,
                id: el.id || null,
                onclick: el.getAttribute('onclick'),
                src: el.src || null,
                alt: el.alt || null,
            });
        });

        document.querySelectorAll('input[type="hidden"]').forEach(function(el) {
            info.campos_ocultos.push({
                name: el.name || null,
                id: el.id || null,
                value: el.value ? el.value.substring(0, 80) : '',
            });
        });

        document.querySelectorAll('input,textarea,select').forEach(function(el) {
            info.todos_inputs.push({
                tag: el.tagName,
                type: el.type || null,
                name: el.name || null,
                id: el.id || null,
                placeholder: el.placeholder || null,
                onclick: el.getAttribute('onclick'),
            });
        });

        return JSON.stringify(info);
    })()
    """
    ws = websocket.create_connection(ws_url, timeout=5)
    ws.send(json.dumps({
        "id": 1,
        "method": "Runtime.evaluate",
        "params": {"expression": js, "returnByValue": True},
    }))
    result = json.loads(ws.recv())
    ws.close()

    exc = result.get("result", {}).get("exceptionDetails")
    if exc:
        raise RuntimeError(f"Exceção JS: {exc}")

    valor = result["result"]["result"]["value"]
    return json.loads(valor)


def listar_targets() -> list:
    """Lista todos os targets CDP (abas, iframes, workers)."""
    with urllib.request.urlopen(f"{CDP_URL}/json/list", timeout=3) as r:
        return json.loads(r.read())


# =============================================================================
# Main
# =============================================================================

def main():
    abrir_chrome()
    aguardar_enter()

    print("[4] Consultando targets CDP...")
    targets = listar_targets()
    targets_resumo = [
        {
            "type": t.get("type"),
            "url":  t.get("url", "")[:120],
            "title": t.get("title", "")[:80],
            "webSocketDebuggerUrl": t.get("webSocketDebuggerUrl"),
        }
        for t in targets
    ]
    print(f"    {len(targets)} targets encontrados.")

    # Pega a aba principal (primeiro target tipo "page" com URL http)
    aba = next(
        (t for t in targets if t.get("type") == "page" and t.get("url", "").startswith("http")),
        None,
    )
    if not aba:
        raise RuntimeError("Nenhuma aba http encontrada nos targets CDP.")

    ws_url = aba["webSocketDebuggerUrl"]
    print(f"[5] Extraindo DOM de: {aba['url'][:80]}")
    dom = extrair_dom(ws_url)

    resultado = {
        "pagina": {
            "url":   dom.get("url"),
            "title": dom.get("title"),
        },
        "targets_cdp":      targets_resumo,
        "iframes":          dom.get("iframes", []),
        "forms":            dom.get("forms", []),
        "hcaptcha_widgets": dom.get("hcaptcha_widgets", []),
        "botoes_gov":       dom.get("botoes_gov", []),
        "campos_ocultos":   dom.get("campos_ocultos", []),
        "todos_inputs":     dom.get("todos_inputs", []),
    }

    with open(OUTPUT_JSON, "w", encoding="utf-8") as f:
        json.dump(resultado, f, ensure_ascii=False, indent=2)

    print(f"\n[✓] Mapeamento salvo em: {OUTPUT_JSON}")
    print(f"    iframes:          {len(resultado['iframes'])}")
    print(f"    forms:            {len(resultado['forms'])}")
    print(f"    hcaptcha_widgets: {len(resultado['hcaptcha_widgets'])}")
    print(f"    botoes_gov:       {len(resultado['botoes_gov'])}")
    print(f"    campos_ocultos:   {len(resultado['campos_ocultos'])}")
    print(f"    todos_inputs:     {len(resultado['todos_inputs'])}")
    print(f"    targets_cdp:      {len(resultado['targets_cdp'])}")


if __name__ == "__main__":
    main()