# Receita Sessions API

API que guarda as sessões dos **9 certificados** do grupo na página
[Minhas Autorizações de Acesso](https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes)
da Receita Federal e responde **em qual certificado um CNPJ está autorizado** (aba *Recebidas*).

O login não é automatizado: o operador loga pelo app desktop (`desktop/receita_app.py`, ver `desktop/README.md`)
e o app envia a sessão para a API.

## Interface web

A API também serve uma página com as mesmas operações do app desktop: **`http://<IP da VM>:3068/`**.
Ela não precisa de serviço novo no Docker.

- **Entrada:** nome + `SECRET_LOGIN`, o mesmo do app (vai no `.env` da API). A conferência é feita no
  servidor; a senha e o `API_SECRET` nunca vão para o navegador.
- **Sessão:** um cookie assinado, HttpOnly e restrito ao próprio site, que vale `WEB_SESSAO_HORAS`
  (padrão 12 h). Ações que mudam algo exigem também o header `X-Web` (proteção contra CSRF).
- **Tentativas erradas:** 5 seguidas no mesmo IP bloqueiam por 5 minutos.
- **O que a web faz:**
  - Sessões: ver o status, Verificar e Verificar todas.
  - CNPJs: espelho com busca, Buscar todos os CNPJs, procurar de novo.
  - Procurar: colar ou importar CNPJs, com Forçar.
  - Fila, ao vivo.
  - RPA Proc completo: Painel, Execuções, Eventos, Resultados e Logs, com o print dos erros.
- **Só no app desktop:** login e Capturar sessão, e Usar sessão. Precisam do Chrome com o certificado da
  máquina do usuário. A rota que entrega os cookies das sessões (`/api/sessions/{id}/credenciais`) continua
  exigindo o `x-api-secret` e nunca aceita a sessão web.

Arquivos: `app/web.py` (entrada e sessão) e `app/web/` (`index.html`, `app.js`, `estilo.css`, sem build).

## Fluxo

1. **De manhã:** no app, *Logar inativos* abre um Chrome por certificado. O operador
   faz o login gov.br e, com a página *Minhas Autorizações* aberta, clica em *Capturar sessão*.
   O app envia cookies, `localStorage`, `sessionStorage` e o user agent para a API.
   A API confere na hora se consegue usar a sessão.
2. **Status:** `session_status.py` abre a página num Chromium headless com a sessão,
   clica em *Recebidas* e lê a tabela (todas as páginas). Se tiver algum CNPJ/CPF, a sessão
   está **ativa**. Se cair no login ou vier vazia, está **inativa**.
   **Limite de 100:** sem filtro, o portal só mostra *"as últimas 100 autorizações"* — nenhuma
   paginação passa disso. Com `LEITURA_COMPLETA=1` (padrão), depois da lista sem filtro a leitura
   filtra a aba por **cada Situação** (Exibir 100, todas as páginas, como o rpa_proc_eletronica)
   e junta tudo. A sessão guarda `leitura_completa` (`true` = todas as situações; `false` = alguma
   situação ficou incompleta; `null` = só a lista sem filtro) e `leitura_por_situacao` (lidos/total).
   A cada `KEEPALIVE_INTERVALO_S` a API refaz isso nas sessões ativas, para mantê-las vivas.
3. **Consulta:** `GET /api/cnpj/{cnpj}` verifica todas as sessões e procura o CNPJ
   nas listas *Recebidas*. A resposta diz o certificado, a empresa, a validade e a situação.
   Se alguma sessão estiver inativa, a busca é feita nas ativas e volta `"completo": false`.

## Fila de buscas e espelho

- **O caro é ler as páginas dos certificados, não procurar o CNPJ nelas.** Por isso a fila
  (`CONSULTA_WORKERS` buscas ao mesmo tempo) faz os jobs de uma mesma leva **compartilharem
  as leituras**. Uma busca forçada de 300 CNPJs lê cada certificado **uma vez**.
  - **Forçado:** o job só aceita leituras de certificado iniciadas depois que ele foi pedido.
  - **Normal:** aceita leituras de até `CONSULTA_CACHE_S` segundos atrás.
- **O espelho (`/api/cnpjs`) é montado a partir da última lista lida de cada certificado.**
  Toda leitura o atualiza: "Verificar", keepalive e buscas da fila. Ele também inclui o registro
  das buscas (`/data/consultas.json`): quando cada documento foi procurado e quais não foram encontrados.
- **Os jobs ficam em memória.** Um restart da API esvazia a fila; o espelho e o registro ficam.

## RPA Proc (etapa final do rpa_proc_eletronica)

O módulo `app/rpa_proc/` faz o que o robô `rpa_proc_eletronica` faz depois do login, como um
**fluxo à parte**: usa a sessão de cada certificado salva no aplogin, sem login, sem
PyAutoGUI e sem tela (Chromium headless no Docker). Para cada certificado, na aba *Recebidas*:

| Fase | O que faz |
|---|---|
| Em Análise | Extrai os dados do modal e grava. Valida no portal (Validar → Confirmar) **só CNPJ, nunca CPF**, só se o registro foi gravado e só com "Validar Em Análise" ligado |
| Expirada / Cancelada | Extrai os dados do modal, incluindo "Dados do Cancelamento" |
| Ativa | Lê o PDF da procuração (fitz → pypdf → OCR) e audita os serviços autorizados |

- **Regras de negócio:** `regras.py` é cópia literal das funções do robô (auditoria de serviços,
  "todos os serviços", datas, cancelamento).
- **Gravação:** a linha vai para `cnpj_certificados` com a mesma chave
  `(cnpj, certificado_sessao, validade)` e os mesmos nomes de `certificado_sessao` do robô
  (`certificados_proc.py`).
- **Plano:** vem do espelho do aplogin (a lista *Recebidas* já lida de cada certificado).
- **Cache:** igual ao `cnpj_ja_processado` do robô. Um item já extraído por completo, com o mesmo
  status, é pulado. Extração incompleta sempre é re-tentada.

**O que vai para o banco** (regra do aplogin; o robô antigo gravava uma linha por procuração de qualquer situação)

| Situação no portal | O que o aplogin grava |
|---|---|
| Em Análise | **Nada.** Com "Validar Em Análise" ligado (produção, só CNPJ), clica em Validar; ela vira Ativa e entra na fase Ativa |
| Expirada / Cancelada | **Só atualiza** a linha que já existe (mesma chave CNPJ + certificado + validade). Nunca insere. Duas na mesma chave: vale a de data mais recente |
| Ativa | **Uma linha por CNPJ + certificado**: validade = a mais longa entre as Ativas, serviços = todos os serviços de todas as Ativas (sem repetir; "todos os serviços" em qualquer uma = todos), data = a mais recente, nome = o da Ativa de validade mais longa. As outras Ativas não são gravadas (linhas que já existem ficam como estão). Se alguma Ativa do CNPJ tiver leitura incompleta, o CNPJ não é gravado nesta execução |

- **"Apenas insert em CNPJs novos"** (Painel, desligado por padrão): antes de gravar, o aplogin confere se o CNPJ já
  tem **alguma** linha no banco neste certificado (qualquer validade). Se tiver, não faz nada com ele; só grava CNPJs
  que ainda não existem. Vale para a execução (simulação e produção); o "Gravar selecionados" à mão não é afetado.
- **Serviços do PDF (Ativa):** cada serviço vem como "Nome Cód.00000". O aplogin lê essa lista como está no PDF,
  com os nomes do portal e inclusive os que não estão na lista-mestre (ex.: PGDAS-D). Sem a lista, usa a lista-mestre.
  `servicos_faltantes` = lista-mestre menos os serviços encontrados.
- **Cache das Ativas:** guarda o que foi lido de cada procuração. Só as novas ou mudadas são abertas de novo, e a
  linha consolidada é montada de novo a cada execução com o que está no portal.

**Modos**
- **Simulação (padrão):** não grava e não valida. Compara cada procuração com o banco e registra
  se *inseriria*, *atualizaria* (quais campos) ou se está *igual ao banco*.
- **Produção:** grava (upsert). Linha **igual ao banco não é gravada**: `atualizado_em` e `origem` (APLOGIN) só
  mudam quando o aplogin muda algum dado de verdade. A validação de "Em Análise" é uma chave separada, desligada por padrão.
- **Proteção de serviços** (ligada por padrão): se a leitura atual vier incompleta (ex.: PDF sem texto),
  o upsert mantém os serviços que já estão no banco, em vez de apagá-los.

**Segmentação**
- O módulo tem navegador próprio (aberto e fechado a cada execução), agendador próprio e dados em
  `/data/rpa_proc/`.
- Ele só **lê** as sessões e o espelho. Não muda status de sessão, cookies, espelho nem a fila de CNPJs.

**Gravar itens de uma simulação ("ok, então faça isso")**
- Em *Resultados* de uma **simulação**, marque os itens e clique em **Gravar selecionados no banco...**.
- Primeiro vem uma **prévia**, e nada é gravado ainda. Para cada item, ela mostra o que vai mudar **agora** no banco.
- Se a linha mudou no banco depois da simulação (ex.: o RPA antigo gravou), o item aparece como **conflito** e é
  pulado. Ele só é gravado se você marcar "gravar também os itens em conflito".
- Ao confirmar, cada item é gravado com o mesmo upsert da produção. As regras são as mesmas: COALESCE e proteção
  de serviços.
- Tudo vai para um diário de desfazer próprio (`apl-...`). A tela marca o item como "gravado à mão por Fulano".
- A produção não precisa refazer esses itens: eles entram no cache dela.
- O **Validar** do portal (Em Análise → Ativa) não é feito por aqui. Ele precisa do navegador e só acontece numa
  execução em produção.

**Desfazer** (sub-aba *Desfazer*, `/data/rpa_proc/desfazer/`)
- **Antes de gravar:** toda gravação no banco salva no disco a linha completa como estava, ou "não existia".
  Isso vale para o upsert da produção, o UPDATE do Validar e o "gravar selecionados".
- **Depois de gravar:** a API lê a linha de volta e salva como ficou.
- **Sem conseguir ler a linha antes, a produção não grava.** O item fica com erro e é refeito na próxima execução.
- **Um diário por execução em produção** e um por "gravar selecionados". Cada gravação mostra como era → como ficou.
- **Desfazer tudo ou só as selecionadas**, sempre com prévia:
  - linha que foi **inserida** → é apagada;
  - linha que foi **atualizada** → todos os campos voltam ao que eram;
  - linha que **mudou depois** do aplogin (outro processo) → **conflito**: fica como está e aparece na prévia.
- **Desfazer só a marcação (sem mudança):** volta `atualizado_em` e `origem` das gravações em que nenhum dado
  mudou. Isso corrige as linhas marcadas como APLOGIN por versões anteriores, que gravavam também as linhas iguais.
  As gravações com mudança real ficam.
- **Baixar SQL de desfazer:** o mesmo diário vira um script (`BEGIN … COMMIT`) para rodar no SQL Editor do
  Supabase, sem o aplogin. Cada comando só mexe na linha se ela ainda tiver o `atualizado_em` e a `origem` que o
  aplogin gravou.
- **Rotas:**
  - `POST /api/rpa-proc/execucoes/{id}/gravar` com `{"itens": [...], "confirmar": false|true, "forcar": false}`;
  - `GET /api/rpa-proc/desfazer` e `GET /desfazer/{id}`;
  - `POST /api/rpa-proc/desfazer/{id}` com `{"itens": [...]|null, "confirmar": false|true}`;
  - `GET /api/rpa-proc/desfazer/{id}/sql`.
- **Onde fica:** os diários ficam no volume do Docker. Para guardar uma cópia fora da VM:

```bash
docker compose cp receita-api:/data/rpa_proc/desfazer ./desfazer_backup
```

**Agenda:** com o RPA ligado, dentro da janela (padrão 00:00–08:00), uma execução começa quando a
anterior terminou há `intervalo_min` minutos. "Executar agora" ignora a janela.

**Registro** (`/data/rpa_proc/`)
- `eventos.jsonl`: tudo que rolou.
- `execucoes.json`: o histórico das execuções.
- `resultados/<execução>.jsonl`: cada procuração, com a linha do banco como estava (`antes`), a linha gravada ou que
  seria gravada e as diferenças.
- `aplicados/<execução>.json`: os itens de uma simulação gravados à mão (quem, quando, diário).
- `desfazer/`: o diário de desfazer de cada gravação no banco.
- `debug_pdfs/`: PDFs com texto insuficiente.

**OCR:** a cascata é a mesma do robô: fitz → pypdf → Tesseract em português a 300 dpi. Só sobe de nível
se o texto ainda for insuficiente, e uma página que falha no OCR não descarta as outras. A versão do
Tesseract aparece no Painel; no Docker (Ubuntu 22.04) é a 4.1, e no Windows o robô antigo usa a do instalador
UB Mannheim. Erros do RPA guardam o print e o HTML da página em `/data/rpa_proc/anexos/` (rota
`GET /api/rpa-proc/anexos/{execução}/{arquivo}`).

Rotas: `GET /api/rpa-proc/status` · `PUT /config` · `POST /executar` · `POST /parar` ·
`GET /execucoes` · `GET /execucoes/{id}/resultados` · `GET /eventos?desde=&execucao=&nivel=` ·
`DELETE /cache?modo=`. Variáveis: veja a seção RPA Proc do `.env.example`.

## Rotas

Todas exigem o header `x-api-secret`, menos `/api/health`.
O `{id}` aceita o id 1–9, o CNPJ do certificado ou o `profile_key`.

| Método | Rota | O que faz |
|---|---|---|
| GET  | `/api/health` | Saúde + `versao` e `recursos` (o app avisa quando a API está desatualizada) |
| GET  | `/api/logs` | Log técnico de tudo que roda na API (`?desde=&nivel=DEBUG\|INFO\|WARNING\|ERROR&modulo=&q=`). Também em `/data/logs/api.log` |
| GET  | `/api/certificados` | Os 9 certificados |
| GET  | `/api/sessions` | Status salvo de cada sessão (não abre a página) |
| POST | `/api/sessions/status` | Verifica todas agora |
| GET  | `/api/sessions/{id}` | Status salvo de uma sessão |
| POST | `/api/sessions/{id}/status` | **session_status**: abre a página e diz se está ativa |
| POST | `/api/sessions/{id}/cookies` | Recebe o login do app desktop (`cookies`, `origin`, `local_storage`, `session_storage`, `user_agent`, `titular_cnpj`) |
| GET  | `/api/sessions/{id}/recebidas` | Lista *Recebidas* (`?atualizar=false` = última leitura, sem abrir a página) |
| GET  | `/api/sessions/{id}/credenciais` | Sessão completa (cookies + storage) para o "Usar sessão" do app. Dá acesso à conta: só com o secret |
| GET  | `/api/sessions/{id}/html` | HTML da última leitura (para ajustar os seletores) |
| POST | `/api/cnpj/jobs` | **Fila:** coloca vários CNPJs/CPFs na fila de busca (`{"cnpjs": [...], "forcar": true, "cliente": "..."}`). Um job por documento |
| POST | `/api/leituras` | **Buscar todos os CNPJs:** um job por certificado na fila, que relê a aba *Recebidas* inteira e atualiza o espelho (`{"sessoes": ["3", "8"]}`; sem `sessoes` = os 9) |
| GET  | `/api/cnpj/jobs` | Fila em tempo real: contagem, rodando, na fila (com posição), concluídos. `?ids=a,b` devolve só esses |
| GET  | `/api/cnpj/jobs/{job}` | Um job |
| DELETE | `/api/cnpj/jobs/concluidos` | Tira os concluídos da lista da fila |
| GET  | `/api/cnpjs` | **Espelho:** todos os CNPJs/CPFs das abas *Recebidas* de todos os certificados + os procurados e não encontrados. `?q=` filtra por CNPJ ou nome |
| GET  | `/api/cnpj/{cnpj}` | Em qual certificado o CNPJ/CPF está (`?forcar=true` ignora o cache) |

Exemplo de resposta da consulta:

```json
{
  "encontrado": true,
  "completo": true,
  "mensagem": "Está no certificado Audit Tecnologia (44.158.057/0001-99): a empresa se chama MULTICOLOR - INDUSTRIA E COMERCIO DE PIGMENTOS LTDA., a validade é 30/11/2026 e a situação atual é Ativa.",
  "resultados": [{ "certificado": {"id": 8, "nome": "Audit Tecnologia"}, "empresa": "MULTICOLOR ...",
                   "documento": "89.142.103/0001-08", "validade": "30/11/2026", "situacao": "Ativa" }],
  "sessoes": { "total": 9, "ativas": ["..."], "inativas": [] }
}
```

## aplogs (monitoramento)

Com `APLOGS_URL` e `APLOGS_KEY` no `.env`, a API se conecta à **aplogs** (central de logs e monitoramento,
repo `Grupo-Studio/aplogs`, porta 3070) e aparece lá como **RPA Procurações Eletrônicas**. O módulo é
`app/aplogs.py`. Sem as duas variáveis, nada é enviado.

| A cada | O que vai |
|---|---|
| 5 s | Logs novos do log técnico (nível ≥ `APLOGS_NIVEL_LOG`, padrão INFO) e os jobs que mudaram: execuções do RPA Proc (com progresso por certificado) e leituras de certificado |
| 30 s (`APLOGS_INTERVALO_S`) | Heartbeat com a **rotina do RPA Proc**, sessões ativas e fila de CNPJ; a fila `busca_cnpj`; os problemas atuais |
| Ao salvar a configuração do RPA Proc | Heartbeat e problemas na hora (≤ 5 s). A mudança vai para os logs com quem mudou (nome do app ou da web) |
| Ao desligar | Os logs que faltam e um heartbeat `parando` (a aplogs entende que foi desligamento, não queda) |

- **Rotina no card da aplogs:** `rpa_proc.ligado`, `modo`, `janela`, `proxima_execucao`, `ultima_execucao`, mais
  as sessões ativas. O detalhe do serviço (JSON do heartbeat) traz a rotina completa em `rpa_proc.rotina`
  (intervalo, fases, certificados, validar Em Análise, proteger serviços, origem) e o resumo da última execução.
  A rotina continua sendo configurada só no aplogin (app ou web): a aplogs só mostra e vigia.
- **Problemas** (envio de estado: o que some é resolvido sozinho na aplogs):
  - `sessao:<id>`: certificado inativo ou sem login (aviso).
  - `rpa_proc:execucao`: a última execução falhou (erro).
  - `rpa_proc:erros_itens`: a última execução terminou com itens com erro (aviso).
  - Só com o RPA **ligado**, os problemas da rotina:
    - `rpa_proc:agendador`: o laço que dispara as execuções parou há mais de 2 min (crítico).
    - `rpa_proc:atrasada`: a janela está aberta e a execução agendada não começou depois do intervalo + 10 min (erro).
    - `rpa_proc:sem_sessao`: certificados da rotina sem sessão ativa, que vão ser pulados (aviso).
- **Status:** `degradado` quando nenhuma sessão está ativa, quando a última execução do RPA Proc falhou ou quando
  a rotina tem problema de erro/crítico; `ok` no resto.
- Mudanças de configuração, parada pedida e limpeza de cache vão para os logs (módulo `rpa_proc`) com quem fez.
  Se a API parar de mandar heartbeat, a aplogs marca **offline** e abre um problema crítico.
- Se a aplogs estiver fora, a API segue normal: os envios falham em silêncio (um aviso no log) e os logs vão
  quando ela voltar, enquanto estiverem no buffer de memória.
- `GET /api/health` mostra o estado da conexão em `aplogs`.
- **Chave da instância no heartbeat:** IP da VPS + repositório. Vão nos campos da aplogs (`host` = IP,
  `repositorio`, `branch`, `commit`), juntos em `chave` no corpo e em `dados.chave` (aparece no card).
  - IP: `APLOGS_IP` do `.env` (recomendado: dentro do Docker o container não vê o IP da VPS); sem ele,
    o IP pelo qual o app/web chamou a API (cabeçalho `Host`, ex.: `192.168.1.100:3068`); por último, o IP local.
  - Repositório: `APLOGS_REPOSITORIO` (padrão `Grupo-Studio/aplogin`). Branch/commit: suba com
    `GIT_COMMIT=$(git rev-parse HEAD) GIT_BRANCH=$(git branch --show-current) docker compose up -d --build`.

## Subir com Docker

Na raiz do repositório:

```bash
cp .env.example .env
```

Edite o `API_SECRET` no `.env`. Depois:

```bash
docker compose up -d --build
```

A API sobe em `http://<host>:3068` (porta `API_PORT`). As sessões ficam no volume Docker
`aplogin_receita-data` (`/data/sessions/<id>.json` e `/data/html/<id>.html`), fora do git. Elas sobrevivem a
`docker compose up --build` e a `docker compose down`. **Só `docker compose down -v` apaga as sessões.**

Para fazer uma cópia das sessões (a pasta `sessions_backup/` está no `.gitignore`):

```bash
docker compose cp receita-api:/data/sessions ./sessions_backup
```

Variáveis: veja `.env.example` (cache da consulta, keepalive, paralelismo, timeout).

## Testes

`tests/mock_receita.py` é uma réplica local da página: SPA com abas, `datatable-body-row/-cell`,
paginação gov.br e redirecionamento para o login sem sessão. Os testes rodam a API inteira contra ela:

```bash
pip install -r requirements.txt pytest httpx
```

```bash
python -m pytest tests -q
```

## Se a Receita mudar a página

Os seletores e a leitura da tabela estão em `app/autorizacoes.py`. O HTML de cada leitura
fica em `GET /api/sessions/{id}/html`. Compare com o que o código espera:
aba com o texto *Recebidas*, linhas `datatable-body-row` com células `datatable-body-cell`,
botão de paginação "Página seguinte".
