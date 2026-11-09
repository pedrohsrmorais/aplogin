# Receita Sessions API

API que guarda as sessões dos **9 certificados** do grupo na página
[Minhas Autorizações de Acesso](https://servicos.receitafederal.gov.br/servico/autorizacoes/minhas-autorizacoes)
da Receita Federal e responde **em qual certificado um CNPJ está autorizado** (aba *Recebidas*).

O login não é automatizado: o operador loga pelo app desktop (`desktop/receita_app.py`, ver `desktop/README.md`)
e o app envia a sessão para a API.

## Fluxo

1. **De manhã:** no app, *Logar inativos* abre um Chrome por certificado. O operador
   faz o login gov.br e, com a página *Minhas Autorizações* aberta, clica em *Capturar sessão*.
   O app envia cookies, `localStorage`, `sessionStorage` e o user agent para a API.
   A API confere na hora se consegue usar a sessão.
2. **Status:** `session_status.py` abre a página num Chromium headless com a sessão,
   clica em *Recebidas* e lê a tabela (todas as páginas). Se tiver algum CNPJ/CPF, a sessão
   está **ativa**. Se cair no login ou vier vazia, está **inativa**.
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

## Rotas

Todas exigem o header `x-api-secret`, menos `/api/health`.
O `{id}` aceita o id 1–9, o CNPJ do certificado ou o `profile_key`.

| Método | Rota | O que faz |
|---|---|---|
| GET  | `/api/health` | Saúde + `versao` e `recursos` (o app avisa quando a API está desatualizada) |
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
