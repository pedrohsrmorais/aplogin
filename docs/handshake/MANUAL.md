# Manual de integração: handshake da API de sessions eCAC

Como um robô pede o cookie de um certificado do eCAC ao servidor de sessions.

O robô conversa com o servidor por passos numerados. Cada resposta diz em que
ponto o servidor está. Quando o certificado não tem sessão, um operador faz o
login manual (captcha). O robô acompanha esse andamento até receber o cookie.

O jeito mais rápido de integrar é copiar o [`ecac_sessions_client.py`](ecac_sessions_client.py),
que já implementa todo o protocolo (seção 8).

---

## 1. Conexão

| Item | Valor |
|---|---|
| Endpoint | `POST http://192.168.4.175:3067/api/handshake` |
| Corpo | JSON (`Content-Type: application/json`) |
| Autenticação | header `x-api-secret: <secret>`. Peça o valor ao responsável pelo servidor e guarde em variável de ambiente, nunca no código |
| Catálogo de códigos | `GET /api/handshake/protocolo` (mesmo header) |

Sem o header, ou com o secret errado, a API responde **401** num formato que não
é o do protocolo: `{"ok": false, "error": "..."}`. Trate isso como erro de configuração.

## 2. Formato das mensagens

**O robô envia:**
```json
{ "id": 2, "conversa_id": "c-43a94da4", "certificado": "operacional" }
```

**O servidor responde:**
```json
{
  "ref": 2,
  "ack": 1,
  "id": 3,
  "codigo": "3.1",
  "evento": "DESCOBERTA_INICIADA",
  "mensagem": "Sem session ativa — iniciando a descoberta da sessão (login manual).",
  "conversa_id": "c-43a94da4",
  "proximo": { "id": 3, "aguardar_s": 5 },
  "dados": { "certificado": { "id": 4, "nome": "Braga Monteiro" }, "job_id": "a1b2c3d4" },
  "ts": "2026-10-08T17:47:04.120Z"
}
```

| Campo | Significado |
|---|---|
| `ref` | O `id` que o robô enviou (eco) |
| `ack` | `1` = mensagem confirmada · `0` = mensagem recusada (nada mudou no servidor) |
| `id` | Passo em que o servidor está agora |
| `codigo` | `"passo.sub"`: o que está acontecendo (tabela da seção 4). **Decida o fluxo por este campo** |
| `evento` | Nome legível do código |
| `mensagem` | Texto para log |
| `conversa_id` | Identificador da conversa |
| `proximo` | Qual `id` enviar a seguir e, se houver, quantos segundos esperar antes. `null` = conversa terminada |
| `dados` | Conteúdo do passo (cookie, posição na fila, etapa…) |

## 3. Passos que o robô envia

| `id` | Passo | Campos | Quando |
|---|---|---|---|
| **1** | Abertura | `cliente` (opcional: nome do robô, aparece nos logs do servidor) | Sempre primeiro. A resposta traz o `conversa_id` |
| **2** | Pedido do cookie | `conversa_id`, `certificado`: id da sessão, `profile_key`, CNPJ (com ou sem pontuação), empresa ou nome. Ex.: `3`, `"varejo"`, `"44.189.727/0001-34"` (tabela na seção 3.1) | Logo após o 1.1, ou para tentar de novo após um 9.x |
| **3** | Acompanhar a descoberta | `conversa_id` | Enquanto receber 3.x, a cada `proximo.aguardar_s` segundos |
| **4** | Encerramento | `conversa_id` | Ao terminar: confirma o recebimento do cookie (ou desiste) |
| **5** | Sessão expirada no portal | `conversa_id`, `certificado`, `motivo` (`DCTFWEB_SEM_SESSAO`, `ECAC_LOGIN`, `SESSAO_CAIU` ou `CAIXA_POSTAL`), `logged_in_at` (do 2.1 cujo cookie morreu), `detalhe` (opcional) | Sempre que um cookie entregue parar de funcionar no portal. O servidor encerra a sessão velha no eCAC ("Sair com Segurança", libera a vaga do certificado) e inicia um login novo |

### 3.1 Certificados

| `profile_key` | Empresa | CNPJ | id banco `certificados` | sessão API | posição Windows (0-based) |
|---|---|---|---|---|---|
| operacional | Studio Audit/Operacional | 23448109000191 | 7 | 1 | 0 |
| agro | Studio Agronegócios | 36530240000145 | 10 | 2 | 1 |
| varejo | Studio Varejo | 44189727000134 | 8 | 3 | 2 |
| braga | Braga e Monteiro | 01501108000120 | 19 | 4 | 3 |
| spacew | Space W | 36480461000156 | 11 | 5 | 4 |
| bank | Studio Bank | 37852789000119 | 17 | 6 | 5 |
| law | Aliança Legal | 12340921000182 | 13 | 7 | 6 |
| audit | Audit Tecnologia | 44158057000199 | 18 | 8 | 7 |
| store | Studio Store | 48552493000107 | 9 | 9 | 8 |

- **Use o `profile_key` ou o CNPJ.** O *id do banco* **não** é aceito no campo `certificado`: um número é sempre lido como id da **sessão** (o id 8 do banco é Studio Varejo, mas a sessão 8 é Audit Tecnologia).
- **Confira o CNPJ recebido.** `dados.certificado` traz `id`, `nome`, `profile_key`, `empresa`, `cnpj` e `id_banco`; compare o `cnpj` com o esperado antes de usar o cookie.
- **O titular é conferido no login.** A cada login, o servidor confere o CNPJ do titular no portal. Se o operador escolher outro certificado, nada é salvo para o pedido e a descoberta termina em 9.6 com "CERTIFICADO ERRADO: entrou como …".
- **CNPJ de cliente não serve.** CNPJs de clientes representados por procuração (ex.: 83.892.174/0001-33) **não** são certificados. Peça o certificado do procurador; a troca de perfil para o cliente é feita dentro do eCAC.

## 4. Códigos que o servidor devolve

| Código | Evento | HTTP | `ack` | O que o robô faz |
|---|---|---|---|---|
| **1.1** | PEDIDO_RECEBIDO | 200 | 1 | Guarda o `conversa_id` e envia o passo 2 |
| **2.1** | COOKIE_ENTREGUE | 200 | 1 | Usa `dados.cookie_header` / `dados.cookies` e envia o passo 4 |
| **3.1** | DESCOBERTA_INICIADA | 202 | 1 | Espera `aguardar_s` e envia o passo 3 |
| **3.2** | NA_FILA | 202 | 1 | Idem. `dados.posicao_fila` = quantos logins estão na frente |
| **3.3** | ABRINDO_CHROME | 202 | 1 | Idem |
| **3.4** | AGUARDANDO_OPERADOR | 202 | 1 | Idem. O operador está resolvendo o captcha |
| **3.5** | CAPTURANDO_COOKIES | 202 | 1 | Idem. O cookie sai na próxima consulta |
| **3.6** | LOGIN_AUTOMATICO | 202 | 1 | Idem. Das 19h às 9h não há operador: o servidor loga sozinho (standalone) |
| **4.1** | CONVERSA_ENCERRADA | 200 | 1 | Fim |
| **5.1** | SESSAO_EXPIRADA_REGISTRADA | 202 | 1 | Login informado invalidado, login novo iniciado: siga com o passo 3 até o 2.1. Ao passo 5 o servidor também pode responder **2.1** direto (já havia login mais novo), **9.5** (lotado) ou **9.6** (login falhou) |
| 9.1 | REQUISICAO_INVALIDA | 400 | 0 | Bug no robô: falta `id`, `conversa_id` ou `certificado` |
| 9.2 | CONVERSA_INVALIDA | 404 | 0 | Conversa expirou ou o servidor reiniciou: recomeçar do passo 1 |
| 9.3 | PASSO_FORA_DE_ORDEM | 409 | 0 | Enviar o `proximo.id` indicado |
| 9.4 | CERTIFICADO_NAO_ENCONTRADO | 404 | 0 | O certificado pedido não existe: corrigir o nome ou id |
| 9.5 | CERTIFICADO_LOTADO | 503 | 1 | **Certificado lotado** (eCAC 93003, limite de dispositivos): **pule este certificado e siga para o próximo** (`dados.pular_certificado: true`). Ele só volta a ser tentado após `dados.tentar_novamente_em_s` (também no header `Retry-After`); antes disso o servidor responde 9.5 na hora, sem abrir login |
| 9.6 | LOGIN_FALHOU | 503 | 1 | O login manual não concluiu (`mensagem` traz o motivo). Pode tentar de novo com o passo 2 |

> Regra simples: **`id` da resposta = 3 → continue consultando; 2 → recebeu o cookie; 9 → erro.**

## 5. Fluxos

```
Cookie disponível
  → {id:1}                      ← 1.1 PEDIDO_RECEBIDO
  → {id:2, certificado:"x"}     ← 2.1 COOKIE_ENTREGUE   (dados.cookie_header)
  → {id:4}                      ← 4.1 CONVERSA_ENCERRADA

Sem sessão (login manual)
  → {id:1}                      ← 1.1
  → {id:2, certificado:"x"}     ← 3.1 DESCOBERTA_INICIADA
  → {id:3}  (a cada 5 s)        ← 3.2 NA_FILA / 3.3 ABRINDO_CHROME / 3.4 AGUARDANDO_OPERADOR / 3.5 CAPTURANDO_COOKIES
  → {id:3}                      ← 2.1 COOKIE_ENTREGUE
  → {id:4}                      ← 4.1

Certificado lotado → pular
  → {id:1} … → {id:3}           ← 9.5 CERTIFICADO_LOTADO (pular_certificado: true, tentar_novamente_em_s: 1800)
  → {id:2, certificado:"outro"} ← 2.1 / 3.1 …   (segue o lote com outro certificado)

Cookie morreu no portal (ex.: DCTFWeb recusou)
  → {id:5, certificado:3, motivo:"DCTFWEB_SEM_SESSAO", logged_in_at:"<do 2.1>"}
                                ← 5.1 SESSAO_EXPIRADA_REGISTRADA   (ou 2.1 direto, se já havia login mais novo)
  → {id:3}  (a cada 5 s)        ← 3.x …
  → {id:3}                      ← 2.1 COOKIE_ENTREGUE   (logged_in_at SEMPRE mais novo que o informado)
                                   ou 9.5 → pular o certificado
  → {id:4}                      ← 4.1
```

## 6. Regras para o robô

1. **Sempre abra com o passo 1** e use o `conversa_id` devolvido em todas as mensagens seguintes.
2. **Siga o `proximo`:** ele sempre diz o próximo `id` e quanto esperar.
3. **Durante o 3.x, consulte com o passo 3** respeitando `aguardar_s`; não consulte mais rápido que isso.
4. **Tempo total:** um login pode levar **até 15 min**. Das 9h às 19h depende do operador (3.3/3.4); das 19h às 9h o servidor tenta sozinho várias vezes (3.6). Defina um limite total de ~17 min; ao estourar, desista e envie o passo 4. `dados.modo` diz qual modo está rodando (`manual` ou `automatico`).
5. **Sempre termine com o passo 4**, inclusive em erro. Se não enviar, a conversa expira sozinha após 30 min sem mensagens.
6. **Timeout HTTP de ~30 s por request:** toda resposta do handshake é imediata, o servidor não segura a conexão.
7. **9.5 (lotado): pule o certificado.** Deixe os itens dele para depois e siga o lote com os outros certificados (passo 2 com **outro** certificado, na mesma conversa). Vale também quando o 9.5 vem em resposta ao passo 5. O lotado pode ter sido detectado numa captura manual pelo painel, não só no seu pedido. Até `tentar_novamente_em_s` (30 min) o servidor responde 9.5 de imediato para esse certificado; depois disso o próximo pedido tenta logar de novo e, se tiver liberado, volta ao normal.8. **9.2 no meio de uma descoberta** (servidor reiniciou): abra uma conversa nova. O login em andamento não se perde; se terminar, o cookie fica pronto.
9. **Vários robôs** podem pedir o mesmo certificado ao mesmo tempo: compartilham o mesmo login manual e recebem o mesmo cookie.
10. **Não grave os valores dos cookies em log.**
11. **Cookie morreu no portal → passo 5**, com o `logged_in_at` do 2.1 que você usou. Depois dele, o 2.1 desta conversa **nunca** traz o mesmo login (nem um mais velho): ou vem um login novo, ou 9.5/9.6. Não use o `/renovar` para isso: ele não invalida a sessão e o passo 2 seguinte devolveria o mesmo cookie morto.

## 7. Usando o cookie (`dados` do 2.1)

```json
{
  "certificado":   { "id": 2, "nome": "Studio Agro", "profile_key": "agro", "empresa": "Studio Agronegócios",
                     "cnpj": "36530240000145", "id_banco": 10 },
  "logged_in_at":  "2026-10-08T13:17:24.207038+00:00",
  "total_cookies": 22,
  "cookie_header": "ECAC_NONCE_GOVBR=…; ASP.NET_SessionId=…",
  "cookies": [
    { "nome": "ASP.NET_SessionId", "valor": "…", "dominio": "cav.receita.fazenda.gov.br",
      "path": "/", "http_only": true, "secure": false, "samesite": "Lax", "expira": null }
  ]
}
```

- **Requests HTTP diretas ao eCAC:** envie `cookie_header` no header `Cookie`. Ele já traz só os cookies de `cav.receita.fazenda.gov.br`.
- **Navegador (Playwright/Selenium):** use a lista `cookies`, que traz todos os domínios. A função `cookies_para_playwright()` do cliente converte para o formato de `context.add_cookies()`.

> O servidor entrega a sessão que está marcada como ativa, sem conferir antes se o
> eCAC ainda a aceita. Se o eCAC recusar o cookie (por exemplo, redirecionar para o login),
> avise o responsável pelo servidor para que a sessão seja verificada.

## 8. Cliente pronto (Python)

Copie [`ecac_sessions_client.py`](ecac_sessions_client.py) para o robô (dependência: `requests`).

```python
import os
import requests
from ecac_sessions_client import ClienteSessionsECAC, CertificadoLotado, HandshakeErro

api = ClienteSessionsECAC(
    "http://192.168.4.175:3067",
    os.environ["ECAC_API_SECRET"],
    nome_cliente="robo-fiscal",
)

try:
    dados = api.obter_cookie("varejo")           # profile_key, CNPJ ou id da sessão
except CertificadoLotado as e:
    print(f"Certificado lotado, tente em {e.tentar_novamente_em_s}s")
    raise
except HandshakeErro as e:
    print(f"Falhou: {e.codigo} — {e.resposta['mensagem']}")
    raise

r = requests.get(
    "https://cav.receita.fazenda.gov.br/ecac/",
    headers={"Cookie": dados["cookie_header"]},
)
```

`obter_cookie()` executa a conversa inteira (1 → 2 → 3… → 4) e devolve o `dados` do 2.1.
Ela levanta:

| Exceção | Quando |
|---|---|
| `CertificadoLotado` | 9.5. Tem `.tentar_novamente_em_s` |
| `HandshakeErro` | Os demais 9.x. Tem `.codigo` e `.resposta` |
| `TimeoutError` | O login manual passou de `espera_max_s` (padrão 1020 s) |
| `RuntimeError` | Resposta fora do protocolo (ex.: 401 do secret) |

Cada mensagem trocada é registrada com a função `log` (padrão `print`; use `log=logger.info`
ou `log=None`). Os valores dos cookies não entram no log.

**Outras linguagens:** o fluxo é o laço abaixo.
```
r = POST {id:1, cliente}
r = POST {id:2, conversa_id, certificado}
enquanto r.id == 3:
    esperar r.proximo.aguardar_s
    r = POST {id:3, conversa_id}
POST {id:4, conversa_id}
se r.codigo == "2.1": usar r.dados   senão: erro (r.codigo, r.mensagem)
```
