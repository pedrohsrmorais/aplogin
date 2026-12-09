# Receita Sessions API: gerenciador de sessões

API que guarda **várias sessões por certificado** (padrão: 5 para cada um dos 9 certificados do grupo) no portal
da Receita Federal ([servicos.receitafederal.gov.br](https://servicos.receitafederal.gov.br/)) e **empresta essas
sessões às automações do time**. A automação "gruda" numa sessão livre, usa à vontade e depois a devolve.

O login é feito pelo app desktop (`desktop/receita_app.py`, ver `desktop/README.md`), que envia a sessão para a API:
o operador loga cada sessão no Chrome, ou deixa o **Login automático** do app rodando. Ele parte de uma sessão Google,
clica em "Entrar com gov.br" e em "Seu certificado digital", e o Chrome escolhe o certificado sozinho. A API não muda:
o robô usa as mesmas rotas (`/api/google/reservas` e `/api/sessions/{cert}/{n}/cookies`).

Desde a 3.2 a API guarda também **sessões Google**: sessões do navegador Google Chrome, **sem certificado e sem
login**, capturadas na página inicial do portal. Ficam numa lista livre de até 30. Os robôs reservam essas sessões
em `/api/google/reservas`, do mesmo jeito e com a mesma resposta das sessões de certificado. Ver
[Sessões Google](#sessões-google) e o guia interno [`docs/injecao_sessoes.md`](../docs/injecao_sessoes.md).

> Esta versão (3.x, branch `master`) é só o gerenciador de sessões. O RPA Proc (procurações eletrônicas) e a busca
> de CNPJ (fila, espelho) saíram daqui: estão no **aprap** (`Grupo-Studio/aprap`, orquestrador de automações),
> módulo *RPA Procurações Eletrônicas*, que pega as sessões por `POST /api/reservas`.

## Quem entra e o que pode (login central)

Desde a 3.1, **quem vê qualquer coisa precisa estar autenticado**:
- **Pessoas** (interface web e app desktop) entram com o **e-mail e a senha do apusers**, o login central do grupo.
  O apusers diz quem é a pessoa e qual o **papel** dela neste serviço.
- **Automações** (aprap e outros robôs) continuam com o header `x-api-secret`: são máquinas, não pessoas, e não
  dependem do apusers. Se o apusers cair, elas seguem funcionando.

| Papel (no apusers) | Pode |
|---|---|
| `visualizador` (padrão de quem tem acesso sem papel) | Ver sessões, reservas e logs |
| `operador` | Também logar sessões, verificar, **Usar sessão** e liberar reserva de automação |
| `gestor` | Também apagar o login de uma sessão e ver as credenciais (só no app) |

- **Declarados pelo aplogin.** Ao subir, a API declara os três papéis no apusers. O administrador escolhe o papel de
  cada pessoa no painel do apusers, na página do serviço ou na do usuário.
- **Ninguém tem acesso implícito.** Nem o admin do apusers. Num serviço restrito, quem tenta entrar sem acesso recebe
  "Acesso restrito", e o pedido cai nas **Pendências** do apusers.
- **Na tela.** Botão que o papel não permite fica desabilitado. A API confere de novo em toda chamada (`403 sem_permissao`).
- **Mudanças valem sem reabrir o app.** Trocar o papel, tirar o acesso ou desativar a pessoa no apusers vale em até
  **30 s** (cache da conferência do token).

**A chave do apusers fica só no servidor.**
- O app desktop **não carrega segredo nenhum**: manda e-mail e senha para esta API, que fala com o apusers com a
  `APUSERS_KEY` e devolve o token pessoal (vale 15 min e o app renova sozinho).
- A web guarda a sessão **no servidor**: o cookie leva só um id assinado, e os tokens nunca chegam ao navegador.
- **Atualizando da 3.0:** os `.exe` antigos tinham o `API_SECRET` embutido. **Troque o `API_SECRET`** no `.env`
  (e nas automações) depois de distribuir o app novo.

### Atividade (tempo de tela, ações, presença)

O painel do apusers mostra, por pessoa, o tempo em cada tela, as ações e "o que está fazendo agora".

| O quê | Quem manda | Como |
|---|---|---|
| **Ações** (`verificar_sessao`, `verificar_certificado`, `verificar_todas`, `logar_sessao`, `usar_sessao`, `devolver_sessao`, `liberar_sessao`, `apagar_login`, `ver_credenciais`, `baixar_app`; nas sessões Google: `criar_sessao_google`, `recriar_sessao_google`, `verificar_sessao_google`, `verificar_sessoes_google`, `usar_sessao_google`, `devolver_sessao_google`, `liberar_sessao_google`, `apagar_sessao_google`, `ver_credenciais_google`) | **A própria API**, na rota que executou (só se deu certo) | Web e app ficam iguais, e ninguém deixa de registrar |
| **Tempo de tela** (páginas *Sessões Certificado*, *Sessões Google*, *Reservas*, *Logs*) e **presença** (tela, "o que está fazendo", ativo/ocioso/saiu) | **O app e a web**, que são os únicos que sabem | `POST /api/atividade`, no formato do apusers; a API só põe o id da pessoa e repassa |

- **Ocioso:** 5 min sem mexer no app/página (ou janela minimizada / aba escondida) para de contar tempo de tela.
- **Origem:** os eventos levam `metadata.origem` = `app` ou `web` (e `modulo`, `app`, `maquina` no desktop).
- **Envio:** vai em lote, em segundo plano. O apusers fora do ar nunca atrasa nem derruba uma rota.

### Rotas do login central

| Método | Rota | Quem | O que faz |
|---|---|---|---|
| POST | `/api/auth/login` | app desktop | `{email, senha}` → `access_token`, `refresh_token`, `usuario {id, email, nome, papel, permissoes}` |
| POST | `/api/auth/refresh` | app desktop | `{refresh_token}` → par novo (o antigo deixa de valer) |
| POST | `/api/auth/logout` | app desktop (Bearer) | Encerra a sessão no apusers |
| POST | `/api/auth/cadastro` | qualquer um | `{email, nome, senha, area?, cargo?, justificativa?}` → conta **pendente**; aprovada, já entra com acesso aqui |
| GET  | `/api/eu` | app (Bearer) ou web | Usuário, papel e permissões |
| POST | `/api/atividade` | app (Bearer) ou web | `{events: [...], presence: {screen, activity, status}}` (formato do apusers) |
| POST | `/web/entrar` · `/web/sair` · GET `/web/eu` | web | Entrada da interface web (cookie) |
| GET  | `/web/download/info` · `/web/download/receita_app.exe` | web (qualquer papel) | Botão **Download**: o app desktop está publicado? / baixa o `.exe` |

Erros do login central vêm com `codigo` estável:
- `credenciais_invalidas`, `acesso_restrito` (com `pedido`), `usuario_pendente`;
- `token_expirado` (o app renova), `sem_permissao`, `so_app`;
- `login_central_fora` / `login_central_mal_configurado` (503).

Arquivos: `app/acesso.py` (apusers, papéis, permissões, atividade), `app/autorizacao.py` (quem chama + `exigir()`),
`app/rotas_acesso.py`, `app/web.py`, e `app/apusers_client.py` (copiado do apusers, não edite).

## Estados de uma sessão de certificado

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

As rotas de reserva aceitam o header `x-api-secret` (automações) ou o token de uma pessoa com papel `operador`/`gestor`
pelo app desktop (o **Usar sessão**; o nome da pessoa vai na frente do `cliente`). Nunca aceitam a sessão da interface web.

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

## Rotas de sessões de certificado

Todas exigem autenticação, menos `/api/health`: `x-api-secret` (automações, pode tudo) ou uma pessoa (app/web),
conforme o papel: ver = qualquer papel; verificar, logar, liberar = `operador`; apagar e credenciais = `gestor`.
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
| GET  | `/api/sessions/{cert}/{n}/credenciais` | Cookies + storage **sem reservar** (inspeção pelo time). `x-api-secret` ou `gestor` pelo app (nunca pela web). Automações devem usar `/api/reservas` |
| GET  | `/api/sessions/{cert}/{n}/html` | HTML da última verificação (para ajustar os seletores) |

**Mudou em relação à versão 2.x.** As rotas de sessão ganharam o `/{n}`. Saíram:
- `/api/sessions/{id}/recebidas`;
- `/api/cnpj/...`, `/api/cnpjs` e `/api/leituras`;
- `/api/rpa-proc/...`.

## Sessões Google

Sessões do navegador **Google Chrome**, **sem certificado e sem login**. A pessoa abre um Chrome limpo pelo app
desktop na página inicial do portal (`https://servicos.receitafederal.gov.br/`) e clica em **Capturar sessão**. O
app manda para a API tudo o que o navegador guardou: todos os cookies, o localStorage e o sessionStorage da página
e o user agent. Os robôs reservam essas sessões como reservam as de certificado.

- **Lista livre, sem certificado.** Ids de 1 a `GOOGLE_MAX_SESSOES` (padrão **30**, "só para ter um limite").
  - Criar ocupa o menor id vago.
  - **Recriar** recaptura na mesma sessão.
  - **Apagar** libera o id.
- **Estados:** `active` (**Livre**), `busy` (**Ocupada**) e `inactive` (**Inativa**). Não existe "sem login":
  uma sessão Google só existe depois de capturada.
- **Verificação e session renewer:** iguais aos das sessões de certificado.
  - A API abre a página da sessão no Chromium dela, com os cookies, o storage e o user agent da sessão (mesmo
    `navegador.contexto_da_sessao`). O renewer faz isso a cada `KEEPALIVE_INTERVALO_S` com as livres.
  - Página aberta (HTTP < 400): **ativa**. A API guarda os cookies e o storage renovados pela visita.
  - HTTP 4xx/5xx: **inativa**, com o motivo.
  - Falha de rede ou timeout não condena a sessão: só vai para `ultimo_erro`.
  - Se a página abrir em outro endereço, a sessão continua ativa, com um aviso no motivo.
- **Reservas:** mesmo contrato das de certificado.
  - Mesmos limites: `RESERVA_DURACAO_S`, `RESERVA_MAX_S` e `RESERVA_ESPERA_MAX_S`.
  - A fila de espera é **uma só**: qualquer sessão Google livre serve. A API entrega a usada há mais tempo.
  - Reserva vencida ou liberada é verificada antes de voltar.
- **Permissões:** as mesmas das sessões de certificado, sem papel novo no apusers.
  - Ver: qualquer papel.
  - Criar, recriar, verificar e liberar: `operador`.
  - Apagar e credenciais: `gestor`.
- **Código separado:** `app/google_store.py`, `app/google_status.py`, `app/google_reservas.py` e
  `app/rotas_google.py`. As sessões de certificado não usam nada disso, e o código delas não mudou. Os dados ficam
  em `/data/google/<id>.json`.

### Rotas

| Método | Rota | O que faz |
|---|---|---|
| GET  | `/api/google/sessoes` | Lista, `contagem` (`total`, `livres`, `ocupadas`, `verificando`, `inativas`, `esperando`, `limite`) e fila de espera |
| POST | `/api/google/sessoes` | Recebe uma captura **nova** do app (`cookies`, `origin`, `local_storage`, `session_storage`, `user_agent`, `url`, `maquina`). Cria a próxima sessão e já verifica. Limite atingido: `409` |
| POST | `/api/google/sessoes/status` | Verifica agora todas as que não estão ocupadas |
| GET  | `/api/google/sessoes/{n}` | Uma sessão (status, motivo, quem capturou, reserva atual sem token, usos) |
| POST | `/api/google/sessoes/{n}/cookies` | **Recriar**: recaptura na mesma sessão. Ocupada: `409` |
| POST | `/api/google/sessoes/{n}/status` | Verifica agora. Ocupada: `409` |
| POST | `/api/google/sessoes/{n}/liberar` | Tira a reserva de uma automação travada (verifica antes de voltar) |
| DELETE | `/api/google/sessoes/{n}` | Apaga a sessão e libera o id. Ocupada: `409` |
| GET  | `/api/google/sessoes/{n}/credenciais` | Cookies e storage **sem reservar**. Só `x-api-secret` ou `gestor` pelo app (nunca pela web) |
| GET  | `/api/google/sessoes/{n}/html` | HTML da última verificação |
| POST | `/api/google/reservas` | **Robôs:** reserva uma sessão Google livre: `{"cliente", "duracao_s"?, "esperar_s"?, "sessao"?}` |
| GET  | `/api/google/reservas` | Reservas em andamento (sem token) e quem está esperando |
| GET  | `/api/google/reservas/{token}` | A reserva (com os cookies de novo) |
| POST | `/api/google/reservas/{token}/renovar` | Novo prazo: `{"duracao_s": 1800}` |
| POST | `/api/google/reservas/{token}/concluir` | Devolve. Aceita `invalida`, `motivo`, `cookies`, `local_storage` e `session_storage`, como as de certificado |

### Reserva para os robôs

```json
POST /api/google/reservas
{ "cliente": "robo-consulta", "duracao_s": 1800, "esperar_s": 120 }
```

Resposta `201`: os mesmos campos da reserva de certificado (`token`, `sessao`, `cliente`, `inicio`, `expira_em`,
`duracao_s`, `esperou_s`, `url`, `url_verificacao`, `cookies`, `origin`, `local_storage`, `session_storage`,
`user_agent`). Troca só uma coisa: no lugar de `certificado` vem `"tipo": "google"`. Sem sessão livre: `409`
(ou espera na fila com `esperar_s`).

**Como montar o navegador e injetar:** igual às sessões de certificado. Os detalhes e o código estão em
[`docs/injecao_sessoes.md`](../docs/injecao_sessoes.md).

## Interface web

A API serve uma página em **`http://<IP da VM>:3068/`**, sem serviço novo no Docker.

- **Entrada:** e-mail + senha do login central (apusers). Tem também **Criar conta** (fica pendente até o admin aprovar).
- **Sessão:** guardada no servidor (`/data/web_sessoes.json`); o cookie (assinado, HttpOnly, SameSite=Strict) leva só
  um id e vale por `WEB_SESSAO_HORAS`. O token do apusers é renovado sozinho, uma vez só, mesmo com várias abas.
  - Ações que mudam algo exigem também o header `X-Web` (proteção contra CSRF).
  - Tentativas de senha: limitadas pelo apusers, pelo IP de quem está no navegador.
- **Botões:** seguem o papel da pessoa (ver a tabela em *Quem entra e o que pode*).
- **Sessões Certificado:** cada certificado com as suas sessões e o status de cada uma. Tem *Verificar* (sessão,
  certificado, todas) e *Liberar*.
- **Sessões Google:** a lista das sessões Google, com status, quem capturou e quem está usando. Tem *Verificar*,
  *Verificar todas* e *Liberar*. Criar e recriar ficam só no app desktop.
- **Reservas:** o que está em uso, por qual automação, desde quando, quando vence, e quem está esperando.
- **Logs:** o log técnico ao vivo.
- **Só no app desktop:**
  - o login (*Capturar sessão*), que precisa do Chrome com o certificado da máquina do usuário;
  - criar, recriar e apagar sessões Google (precisam do Chrome da máquina);
  - o *Usar sessão*;
  - o *Login automático* (precisa dos certificados instalados na máquina).
- **Fechado para a web:** reservas e credenciais, que entregam cookies, nunca aceitam a sessão web.
- **Download:** botão no topo que baixa o app desktop (`receita_app.exe`) para quem entrou, qualquer papel. O arquivo
  vem de `APP_DESKTOP_DIR`, que no Docker é a pasta `desktop\entrega` da máquina da API, montada só para leitura.
  Sem o `.exe` lá, o botão fica desligado. Como publicar: `desktop/README.md`.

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
  - `google:sessoes` com severidade **aviso**: há sessões Google inativas.
- **Sessões Google:** vão no heartbeat (`dados.sessoes_google`, `dados.reservas_google`, resumo na mensagem) e na
  fila `reservas_sessoes_google`. Elas não mudam o status `degradado`, que continua sendo só das sessões de
  certificado.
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

Edite o `API_SECRET` e preencha `APUSERS_URL` + `APUSERS_KEY` no `.env` (o painel do apusers mostra as duas ao
cadastrar o serviço). Depois:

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

`tests/mock_apusers.py` é uma réplica do apusers (login, verificação, renovação, atividade) com usuários de cada
papel. `tests/test_acesso.py` e `tests/test_web.py` cobrem o login central: app e web, permissões, renovação,
revogação, atividade, apusers fora do ar.

`tests/test_google.py` cobre as sessões Google:
- captura e recaptura, limite, verificação e página recusada (HTTP 403);
- reservas: fila, renovar, concluir, inválida, vencimento e liberação;
- permissões;
- a **injeção**: a reserva Google, aberta com o mesmo código das de certificado, entrega à página o cookie, o
  storage e o user agent da captura;
- e que as sessões de certificado não mudam.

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
