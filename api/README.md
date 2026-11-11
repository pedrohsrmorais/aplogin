# Receita Sessions API: gerenciador de sessões

API que guarda **várias sessões por certificado** (padrão: 5 para cada um dos 9 certificados do grupo) no portal
da Receita Federal ([servicos.receitafederal.gov.br](https://servicos.receitafederal.gov.br/)) e **empresta essas
sessões às automações do time**. A automação "gruda" numa sessão livre, usa à vontade e depois a devolve.

O login não é automatizado. O operador loga cada sessão pelo app desktop (`desktop/receita_app.py`, ver
`desktop/README.md`), e o app envia a sessão para a API.

> Esta versão (3.x, branch `portal-receitas-multi-sessions`) é só o gerenciador de sessões. O RPA Proc
> (procurações eletrônicas) e a busca de CNPJ (fila, espelho) saíram daqui: estão no **aprap**
> (`Grupo-Studio/aprap`, orquestrador de automações), módulo *RPA Procurações Eletrônicas*, que pega as
> sessões por `POST /api/reservas`. A branch `portal-receita` continua com a versão antiga (tudo junto).

## Estados de uma sessão

Uma sessão é o par **certificado + número** (ex.: certificado 8, sessão 3; aparece como `8-3`).

| Status | Na tela | O que é |
|---|---|---|
| `active` | **Livre** | Logada, funcionando e disponível para reservar |
| `busy` | **Ocupada** | Reservada por uma automação (ou pelo "Usar sessão" do app) |
| `inactive` | **Inativa** | O session renewer (ou uma verificação) não conseguiu entrar com ela. Precisa de login de novo |
| `sem_login` | **Sem login** | Nenhum login enviado ainda |

```
sem_login ──login──▶ active ◀──concluir── busy
                      │  ▲                  ▲
          renewer não │  │ login            │ reservar
          conseguiu   ▼  │                  │
                    inactive        active ─┘
```

- **Session renewer:** a cada `KEEPALIVE_INTERVALO_S` (padrão 10 min), a API abre a página
  *Minhas Autorizações* com cada sessão **livre**. Isso mantém a sessão viva no servidor da Receita.
  - Se não conseguir entrar (caiu no login, ou a aba *Recebidas* veio vazia), a sessão fica **inativa**.
    É a mesma lógica da versão anterior.
  - Sessões **ocupadas** ficam de fora: quem está com elas é quem as usa.
- **Verificando:** enquanto a API abre a página com uma sessão, ela não é entregue a ninguém.

## Fluxo

1. **Criar as sessões (operador, no app desktop).**
   - *Logar pendentes* abre um Chrome limpo para a sessão 1 do certificado 1. O operador faz o login gov.br e
     clica em *Capturar sessão*. Em seguida o app abre a sessão 2 do certificado 1, e assim até a última
     sessão do último certificado.
   - Cada login é independente: perfil do Chrome novo a cada vez.
   - No fim da sequência, o app verifica de novo os certificados que logou. Assim ele confirma que os logins
     novos não derrubaram as sessões anteriores do mesmo certificado.
2. **Usar (automações).**
   - A automação reserva uma sessão: `POST /api/reservas`. A sessão fica **ocupada**.
   - A resposta traz o `token` da reserva e os cookies/storage para usar.
3. **Concluir.**
   - A automação devolve a sessão: `POST /api/reservas/{token}/concluir`. A sessão volta a ficar **livre**.
   - Se a sessão não funcionou, a automação manda `"invalida": true` e a sessão fica **inativa**.
4. **Prazo.**
   - Toda reserva vence (`expira_em`, padrão 30 min). Para atividades longas, a automação renova:
     `POST /api/reservas/{token}/renovar`.
   - Reserva vencida (a automação travou ou esqueceu de concluir): a sessão é liberada sozinha e **verificada
     antes** de ser entregue de novo.

## Reservas (para as automações)

Todas as rotas de reserva exigem o header `x-api-secret` (o mesmo `API_SECRET` do `.env`).
Elas não aceitam a sessão da interface web.

### `POST /api/reservas`: reservar uma sessão

```json
{ "certificado": "8", "cliente": "robo-dctfweb", "duracao_s": 1800, "esperar_s": 120 }
```

| Campo | |
|---|---|
| `certificado` | id (1–9), CNPJ (com ou sem pontuação) ou `profile_key` (ex.: `audit`) |
| `cliente` | Nome da automação: aparece nas telas, nos logs e na aplogs |
| `duracao_s` | Prazo da reserva (padrão `RESERVA_DURACAO_S` = 1800; máximo `RESERVA_MAX_S` = 14400) |
| `esperar_s` | Sem sessão livre, **espera na fila** até isso (máximo `RESERVA_ESPERA_MAX_S` = 600). `0` (padrão) = responde 409 na hora |
| `sessao` | Opcional: uma sessão específica (ex.: `3`). Sem fila de espera |

**Fila de espera.**
- Quem pede com `esperar_s` entra numa fila **por certificado**, por ordem de chegada.
- Quando uma sessão do certificado fica livre, ela vai para o primeiro da fila.
- A sessão pode ficar livre por conclusão, vencimento ou login novo.
- Entre as sessões livres, a API entrega a usada há mais tempo, para revezar as 5.

Resposta `201`:

```json
{
  "ok": true,
  "token": "Qx3...",
  "certificado": { "id": 8, "nome": "Audit Tecnologia", "cnpj": "44.158.057/0001-99", "sessoes": 5, "...": "..." },
  "sessao": 3,
  "cliente": "robo-dctfweb",
  "inicio": "2026-11-11T17:06:00+00:00",
  "expira_em": "2026-11-11T17:36:00+00:00",
  "duracao_s": 1800,
  "esperou_s": 0.0,
  "url": "https://servicos.receitafederal.gov.br/",
  "url_verificacao": "https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes",
  "cookies": [{ "name": "...", "value": "...", "domain": "...", "path": "/", "expires": 0, "httpOnly": true, "secure": true, "sameSite": "Lax" }],
  "origin": "https://servicos.receitafederal.gov.br",
  "local_storage": { "...": "..." },
  "session_storage": { "...": "..." },
  "user_agent": "Mozilla/5.0 ..."
}
```

Sem sessão livre (ou a espera acabou): `409` com a situação do certificado, por exemplo
`"Nenhuma sessão livre de Audit Tecnologia agora (0 livre(s), 3 ocupada(s), 2 inativa(s), 0 sem login, 1 esperando)"`.

- **Os cookies vêm no formato do Playwright.** Dá para passar direto em `context.add_cookies(...)` ou em
  `storage_state`.
- **Restaure também o storage.** O `localStorage` e o `sessionStorage` são da `origin`. Sem eles, o portal (SPA)
  manda para o login. Use o mesmo `user_agent`.

### Outras rotas de reserva

| Método | Rota | O que faz |
|---|---|---|
| POST | `/api/reservas/{token}/renovar` | Novo prazo a partir de agora: `{"duracao_s": 1800}` (sem corpo = o mesmo prazo do pedido) |
| POST | `/api/reservas/{token}/concluir` | Devolve a sessão (veja os campos abaixo) |
| GET  | `/api/reservas/{token}` | A reserva (com os cookies de novo) |
| GET  | `/api/reservas` | Visão geral por certificado: contagem, reservas em andamento (sem token) e quem está esperando |

Campos do `concluir` (todos opcionais):
- `invalida: true` + `motivo`: a sessão não funcionou e vai para **inativa**.
- `cookies`, `local_storage`, `session_storage`: os valores atualizados durante o uso. A API guarda para
  quem pegar a sessão depois.

Token desconhecido, já concluído ou vencido: `404`.

### Exemplo (Python + Playwright)

```python
import json

import requests
from playwright.sync_api import sync_playwright

API, H = "http://192.168.1.100:3068/api", {"x-api-secret": "<API_SECRET>"}

r = requests.post(f"{API}/reservas", headers=H, timeout=200,
                  json={"certificado": "audit", "cliente": "robo-dctfweb", "esperar_s": 120})
r.raise_for_status()
s = r.json()
try:
    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(user_agent=s["user_agent"], storage_state={
            "cookies": s["cookies"],
            "origins": [{"origin": s["origin"],
                         "localStorage": [{"name": k, "value": v} for k, v in s["local_storage"].items()]}]})
        ctx.add_init_script("""(d => { for (const [k, v] of Object.entries(d))
            if (sessionStorage.getItem(k) === null) sessionStorage.setItem(k, v); })(%s)"""
            % json.dumps(s["session_storage"]))
        page = ctx.new_page()
        page.goto(s["url"])
        # ... a atividade (para coisas longas: POST /reservas/{token}/renovar de tempos em tempos)
        browser.close()
    requests.post(f"{API}/reservas/{s['token']}/concluir", headers=H, json={}, timeout=15)
except Exception as e:
    # Se foi a sessão que não funcionou (caiu no login), avise: ela vai para inativa
    requests.post(f"{API}/reservas/{s['token']}/concluir", headers=H, timeout=15,
                  json={"invalida": "login" in str(e).lower(), "motivo": str(e)[:200]})
    raise
```

## Rotas de sessões

Todas exigem o header `x-api-secret`, menos `/api/health`.
- `{cert}`: id do certificado (1–9), o CNPJ dele ou o `profile_key`.
- `{n}`: número da sessão (1 a `SESSOES_POR_CERTIFICADO`).

| Método | Rota | O que faz |
|---|---|---|
| GET  | `/api/health` | Saúde + `versao`, `recursos` e `sessoes_por_certificado` (o app avisa quando a API está desatualizada) |
| GET  | `/api/logs` | Log técnico de tudo que roda na API (`?desde=&nivel=DEBUG\|INFO\|WARNING\|ERROR&modulo=&q=`). Também em `/data/logs/api.log` |
| GET  | `/api/certificados` | Os certificados (com quantas sessões cada um tem) |
| GET  | `/api/sessions` | Todas as sessões, agrupadas por certificado, com `totais` e a contagem de cada certificado (não abre a página) |
| POST | `/api/sessions/status` | Verifica agora todas as sessões com login que não estão ocupadas |
| GET  | `/api/sessions/{cert}` | As sessões de um certificado + quem está esperando na fila dele |
| POST | `/api/sessions/{cert}/status` | Verifica agora as sessões do certificado |
| GET  | `/api/sessions/{cert}/{n}` | Uma sessão (status, motivo, reserva atual sem token, usos, última reserva) |
| POST | `/api/sessions/{cert}/{n}/status` | Abre a página com a sessão e diz se está ativa. Ocupada: `409` |
| POST | `/api/sessions/{cert}/{n}/cookies` | Recebe o login do app desktop (`cookies`, `origin`, `local_storage`, `session_storage`, `user_agent`, `titular_cnpj`). Ocupada: `409` |
| POST | `/api/sessions/{cert}/{n}/liberar` | Tira a reserva de uma automação travada. A sessão é verificada antes de voltar |
| DELETE | `/api/sessions/{cert}/{n}` | Apaga o login salvo (volta a "sem login"). Ocupada: `409` |
| GET  | `/api/sessions/{cert}/{n}/credenciais` | Cookies + storage **sem reservar** (inspeção pelo time). Só com o `x-api-secret`. Automações devem usar `/api/reservas` |
| GET  | `/api/sessions/{cert}/{n}/html` | HTML da última verificação (para ajustar os seletores) |

**Mudou em relação à versão 2.x.** As rotas de sessão ganharam o `/{n}`. Saíram:
- `/api/sessions/{id}/recebidas`;
- `/api/cnpj/...`, `/api/cnpjs` e `/api/leituras`;
- `/api/rpa-proc/...`.

## Interface web

A API serve uma página em **`http://<IP da VM>:3068/`**, sem serviço novo no Docker.

- **Entrada:** nome + `SECRET_LOGIN`, o mesmo do app. A conferência é feita no servidor.
- **Sessão:** um cookie assinado e HttpOnly, válido por `WEB_SESSAO_HORAS`.
  - Ações que mudam algo exigem também o header `X-Web` (proteção contra CSRF).
  - 5 secrets errados seguidos no mesmo IP bloqueiam por 5 minutos.
- **Sessões:** cada certificado com as suas sessões e o status de cada uma. Tem *Verificar* (sessão, certificado,
  todas) e *Liberar*.
- **Reservas:** o que está em uso, por qual automação, desde quando, quando vence, e quem está esperando.
- **Logs:** o log técnico ao vivo.
- **Só no app desktop:**
  - o login (*Capturar sessão*), que precisa do Chrome com o certificado da máquina do usuário;
  - o *Usar sessão*.
- **Fechado para a web:** reservas e credenciais, que entregam cookies, nunca aceitam a sessão web.

Arquivos: `app/web.py` (entrada e sessão) e `app/web/` (`index.html`, `app.js`, `estilo.css`, sem build).

## aplogs (monitoramento)

Com `APLOGS_URL` e `APLOGS_KEY` no `.env`, a API se conecta à **aplogs** (porta 3070) e aparece lá como
**Sessões Receita (aplogin)** (`APLOGS_SERVICO=aplogin-sessoes-receita`). Sem as duas variáveis, nada é enviado.

| A cada | O que vai |
|---|---|
| 5 s | Logs novos do log técnico (nível ≥ `APLOGS_NIVEL_LOG`) |
| 30 s (`APLOGS_INTERVALO_S`) | Heartbeat com o resumo das sessões (livres, ocupadas, inativas, sem login), a situação de cada certificado, as reservas em andamento (sem token) e quem espera. Vai também a fila `reservas_sessoes` (esperando / ocupadas) e os problemas |
| Ao desligar | Os logs que faltam e um heartbeat `parando` |

- **Problemas:**
  - `certificado:<id>` com severidade **erro**: o certificado não tem nenhuma sessão utilizável.
  - `certificado:<id>` com severidade **aviso**: o certificado tem sessões inativas ou sem login.
- **Status:** `degradado` quando algum certificado não tem nenhuma sessão utilizável.
- **Chave da instância no heartbeat:** IP da VPS + repositório. Vão nos campos da aplogs (`host` = IP,
  `repositorio`, `branch`, `commit`), juntos em `chave` no corpo e em `dados.chave`.
  - IP: `APLOGS_IP` do `.env` (recomendado: dentro do Docker o container não vê o IP da VPS); sem ele, o IP pelo
    qual o app/web/automações chamaram a API (cabeçalho `Host`); por último, o IP local.
  - Repositório: `APLOGS_REPOSITORIO` (padrão `Grupo-Studio/aplogin`). Branch/commit: suba com
    `GIT_COMMIT=$(git rev-parse HEAD) GIT_BRANCH=$(git branch --show-current) docker compose up -d --build`.
- **Atenção ao atualizar:** se o seu `.env` ainda tiver `APLOGS_SERVICO=rpa-procuracoes-eletronicas` (da versão
  anterior), troque pelo novo nome, ou o serviço continua aparecendo com o nome antigo na aplogs.

## Subir com Docker

Na raiz do repositório:

```bash
cp .env.example .env
```

Edite o `API_SECRET` no `.env`. Depois:

```bash
docker compose up -d --build
```

- **Onde fica:** a API sobe em `http://<host>:3068`. As sessões ficam no volume Docker `aplogin_receita-data`:
  `/data/sessions/<certificado>/<sessão>.json` e `/data/html/<certificado>_<sessão>.html`.
- **O que sobrevive:** as sessões e as reservas em andamento sobrevivem a `docker compose up --build` e a
  `docker compose down`. A fila de espera fica em memória: são pedidos HTTP abertos.
- **Migração:** a sessão salva pela versão anterior (`/data/sessions/<id>.json`) vira a **sessão 1** do certificado
  na primeira subida.

Para fazer uma cópia das sessões:

```bash
docker compose cp receita-api:/data/sessions ./sessions_backup
```

## Testes

`tests/mock_receita.py` é uma réplica local da página: SPA com abas, tabela `datatable-body-row`/`datatable-body-cell`,
paginação gov.br e redirecionamento para o login sem sessão. Os testes rodam a API inteira contra ela:
várias sessões, verificação, reservas, fila de espera, renovação, conclusão, vencimento e liberação.

```bash
pip install -r requirements.txt pytest httpx
```

```bash
python -m pytest tests -q
```

## Se a Receita mudar a página

- **Onde ajustar:** os seletores e a leitura da tabela estão em `app/autorizacoes.py`.
- **O que comparar:** o HTML de cada verificação fica em `GET /api/sessions/{cert}/{n}/html`. O código espera:
  - aba com o texto *Recebidas*;
  - linhas `datatable-body-row` com células `datatable-body-cell`.
