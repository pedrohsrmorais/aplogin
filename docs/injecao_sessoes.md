# Como um robô monta o navegador e injeta uma sessão (certificado ou Google)

Documento interno para quem escreve automações que usam as sessões do aplogin.

**Regra:** a sessão Google é injetada **exatamente** como a sessão de certificado. As duas reservas devolvem os
mesmos campos, no mesmo formato. O mesmo código de montagem do navegador serve para as duas. Só mudam a rota e o
corpo do pedido.

| | Sessão de certificado | Sessão Google |
|---|---|---|
| O que é | Login gov.br de um certificado (CNPJ), feito pelo operador | Sessão do navegador Google Chrome **sem login**, na página inicial do portal |
| Reservar | `POST /api/reservas` `{"certificado": "8", "cliente": "...", ...}` | `POST /api/google/reservas` `{"cliente": "...", ...}` (sem certificado) |
| Renovar | `POST /api/reservas/{token}/renovar` | `POST /api/google/reservas/{token}/renovar` |
| Devolver | `POST /api/reservas/{token}/concluir` | `POST /api/google/reservas/{token}/concluir` |
| Página que o robô abre (`url`) | `https://servicos.receitafederal.gov.br/` | A página onde a sessão foi capturada (padrão: `https://servicos.receitafederal.gov.br/`) |
| **Montar o navegador** | **igual** | **igual** |

Header das automações nas duas: `x-api-secret: <API_SECRET>`. Os campos opcionais `duracao_s`, `esperar_s` e
`sessao` funcionam igual nas duas. Os de `concluir` também: `invalida`, `motivo`, `cookies`, `local_storage` e
`session_storage`.

## 1. O que a reserva devolve (as duas)

```json
{
  "token": "Qx3...",
  "sessao": 3,
  "url": "https://servicos.receitafederal.gov.br/",
  "url_verificacao": "https://servicos.receitafederal.gov.br/...",
  "cookies": [{"name": "...", "value": "...", "domain": "...", "path": "/", "expires": 0,
               "httpOnly": true, "secure": true, "sameSite": "Lax"}],
  "origin": "https://servicos.receitafederal.gov.br",
  "local_storage": {"chave": "valor"},
  "session_storage": {"chave": "valor"},
  "user_agent": "Mozilla/5.0 ...",
  "expira_em": "2026-11-23T21:00:00+00:00"
}
```

A reserva de certificado traz também `certificado`. A Google traz `"tipo": "google"`.

## 2. As quatro coisas que precisam ir para o navegador

São as mesmas que a API usa para verificar as sessões (`api/app/navegador.py`, `criar_contexto`). Se faltar
alguma, a página pode não reconhecer a sessão.

1. **Cookies** (`cookies`): já vêm no formato do Playwright. Vão em `storage_state.cookies` (ou em
   `context.add_cookies`).
2. **localStorage** (`local_storage`): pertence à `origin`. Vai em `storage_state.origins`.
3. **sessionStorage** (`session_storage`): o Playwright **não** restaura sozinho. Vai por um *init script* que
   roda antes do JavaScript da página e só preenche o que ainda não existe.
4. **User agent** (`user_agent`): o mesmo do navegador onde a sessão foi capturada.

Depois, abra a `url` da reserva.

## 3. Código (Python + Playwright): o mesmo para as duas

```python
import json

import requests
from playwright.sync_api import sync_playwright

API, H = "http://192.168.1.100:3068/api", {"x-api-secret": "<API_SECRET>"}


def montar_contexto(browser, s: dict):
    """Monta o contexto com a sessão reservada (certificado OU Google). Igual a api/app/navegador.py."""
    ctx = browser.new_context(user_agent=s["user_agent"], locale="pt-BR", timezone_id="America/Sao_Paulo",
                              storage_state={
        "cookies": s["cookies"],
        "origins": [{"origin": s["origin"],
                     "localStorage": [{"name": k, "value": v} for k, v in s["local_storage"].items()]}]})
    ctx.add_init_script("""(d => { for (const [k, v] of Object.entries(d))
        if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })(%s)"""
        % json.dumps(s["session_storage"]))
    return ctx


# Sessão Google:      POST /google/reservas  {"cliente": ...}
# Sessão certificado: POST /reservas         {"certificado": "audit", "cliente": ...}
r = requests.post(f"{API}/google/reservas", headers=H, timeout=200,
                  json={"cliente": "robo-consulta", "esperar_s": 120})
r.raise_for_status()
s = r.json()
base = f"{API}/google/reservas/{s['token']}"          # certificado: f"{API}/reservas/{s['token']}"
try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = montar_contexto(browser, s)
        page = ctx.new_page()
        page.goto(s["url"])
        # ... a atividade (para coisas longas: POST {base}/renovar de tempos em tempos)
        atualizados = ctx.cookies()                     # opcional: devolve os cookies renovados no uso
        browser.close()
    requests.post(f"{base}/concluir", headers=H, json={"cookies": atualizados}, timeout=15)
except Exception as e:
    # A sessão não funcionou? Avise: ela vai para inativa e o time recria
    requests.post(f"{base}/concluir", headers=H, timeout=15,
                  json={"invalida": True, "motivo": str(e)[:200]})
    raise
```

`tests/test_google.py::test_injecao_igual_a_das_sessoes_de_certificado` roda exatamente este jeito de montar
contra a réplica do portal. O teste confere que a página recebe o cookie, o localStorage, o sessionStorage e o
user agent da captura.

## 4. Sem Playwright (Chrome via CDP)

É o que o app desktop faz no "Usar sessão" (`desktop/receita_app.py`, `ChromeSessao.abrir_com`). Vale para as
duas sessões:

1. Abra o Chrome com perfil limpo e `--user-agent=<user_agent>`.
2. Para cada cookie: `Network.setCookie` (`name`, `value`, `domain`, `path`, `secure`, `httpOnly`, `sameSite`,
   e `expires` se for > 0).
3. `Page.enable` e depois `Page.addScriptToEvaluateOnNewDocument`, com um script que, na `origin`, grava o
   `local_storage` no localStorage e o `session_storage` no sessionStorage (só as chaves que não existirem).
4. `Page.navigate` para a `url`, e mantenha a conexão CDP aberta até a página montar.

## 5. Cuidados

- **Sempre conclua** (`/concluir`), mesmo com erro. Reserva esquecida só volta quando vence (`expira_em`, padrão
  30 min), e até lá ninguém usa a sessão.
- **Use o user agent da reserva.** Trocar o navegador "por fora" é o jeito mais fácil de o portal estranhar a
  sessão.
- **Sessão Google não é login.** Ela leva só o que o navegador guardou ao abrir a página: cookies, storage e
  user agent. Antes de colocar um robô para depender dela, teste se o portal aceita a sessão aberta em outra
  máquina (ou no servidor).
- **Reservar uma sessão específica:** `"sessao": n` (sem fila de espera). Sem isso, a API entrega a livre usada
  há mais tempo, para revezar.
