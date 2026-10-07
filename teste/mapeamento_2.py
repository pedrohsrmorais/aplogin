# mapa_iframe_captcha.py
import json, urllib.request
import websocket

CDP_URL = "http://localhost:9222"

# Lista TODAS as abas CDP (iframes aparecem como targets separados)
with urllib.request.urlopen(f"{CDP_URL}/json/list", timeout=3) as r:
    targets = json.loads(r.read())

print(f"Total de targets CDP: {len(targets)}")
print()
for t in targets:
    print(f"  type={t.get('type'):<12} url={t.get('url','')[:80]}")
    ws = t.get("webSocketDebuggerUrl", "")
    if ws:
        print(f"           ws={ws}")
    print()