# mapa_pagina.py
import json, urllib.request
import websocket

CDP_URL = "http://localhost:9222"

with urllib.request.urlopen(f"{CDP_URL}/json", timeout=3) as r:
    tabs = json.loads(r.read())

tab = next(t for t in tabs if t.get("type") == "page")
ws_url = tab["webSocketDebuggerUrl"]
print(f"Aba: {tab['url']}")

ws = websocket.create_connection(ws_url, timeout=5)

js = """
(function() {
    var info = {
        url: window.location.href,
        title: document.title,
        iframes: [],
        forms: [],
        hcaptcha_widgets: [],
        botoes_gov: [],
        campos_ocultos: [],
    };

    // Todos os iframes
    document.querySelectorAll('iframe').forEach(function(f, i) {
        info.iframes.push({
            index: i,
            id: f.id,
            name: f.name,
            src: f.src,
            width: f.width,
            height: f.height,
        });
    });

    // Todos os forms
    document.querySelectorAll('form').forEach(function(f, i) {
        var campos = [];
        f.querySelectorAll('input,textarea,select,button').forEach(function(c) {
            campos.push({
                tag: c.tagName,
                type: c.type,
                name: c.name,
                id: c.id,
                value: c.value ? c.value.substring(0, 60) : '',
                onclick: c.getAttribute('onclick'),
            });
        });
        info.forms.push({ index: i, id: f.id, action: f.action, method: f.method, campos: campos });
    });

    // Widgets hCaptcha
    document.querySelectorAll('[data-sitekey],[class*="hcaptcha"],[class*="h-captcha"]').forEach(function(el) {
        info.hcaptcha_widgets.push({
            tag: el.tagName,
            id: el.id,
            class: el.className,
            sitekey: el.getAttribute('data-sitekey'),
            callback: el.getAttribute('data-callback'),
            src: el.src || null,
        });
    });

    // Botões gov.br
    document.querySelectorAll('[onclick*="validarHcaptcha"],[onclick*="govBr"],[onclick*="submitGovBr"]').forEach(function(el) {
        info.botoes_gov.push({
            tag: el.tagName,
            type: el.type,
            id: el.id,
            onclick: el.getAttribute('onclick'),
            src: el.src || null,
            alt: el.alt || null,
        });
    });

    // Campos hidden
    document.querySelectorAll('input[type="hidden"]').forEach(function(el) {
        info.campos_ocultos.push({ name: el.name, id: el.id, value: el.value.substring(0, 80) });
    });

    return JSON.stringify(info, null, 2);
})()
"""

ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate", "params": {"expression": js, "returnByValue": True}}))
result = json.loads(ws.recv())
ws.close()

valor = result["result"]["result"]["value"]
data = json.loads(valor)
print(json.dumps(data, indent=2, ensure_ascii=False))