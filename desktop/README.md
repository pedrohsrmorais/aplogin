# App desktop — Sessões da Receita

`receita_app.py` é o app do time para o **gerenciador de sessões**. Cada certificado tem várias sessões na API
(padrão 5), que as automações reservam, usam e devolvem (ver `api/README.md`). O app:
- mostra o status de cada sessão de cada certificado: livre, ocupada (e por quem), inativa ou sem login;
- faz o login de cada sessão: o operador resolve o gov.br no Chrome e o app envia a sessão para a API.

> Os arquivos `ecac_launcher.*` desta pasta são do fluxo antigo (eCAC) e não fazem parte do app novo.

## Gerar o executável (Windows)

Precisa de Python 3.10+ no PATH, só na máquina que gera o `.exe`.

1. Crie `desktop\.env` a partir do `.env.example`:

   ```
   API_URL=http://192.168.1.100:3068
   API_SECRET=<o mesmo API_SECRET do .env da API>
   SECRET_LOGIN=<senha de entrada do app>
   ```

   O `SECRET_LOGIN` é a senha que o usuário digita para entrar no app. É diferente do `API_SECRET`
   e vai para dentro do `.exe` só como hash.

2. Dentro da pasta `desktop\`, rode o build (ou dê dois cliques no arquivo):

   ```bash
   build_exe.bat
   ```

3. O executável fica em `desktop\entrega\receita_app.exe`. As máquinas do time precisam só dele e do
   **Google Chrome**. Não precisam de Python.

Os valores do `desktop\.env` vão **para dentro do `.exe`**. Sem `SECRET_LOGIN` e `API_SECRET`, o app fica bloqueado.

## Trocar a API sem gerar o `.exe` de novo

O app procura a configuração nesta ordem (a última que existir vale):

1. Padrão: `API_URL=http://192.168.1.100:3068`
2. O que foi embutido no build (`desktop\.env`)
3. Um arquivo `.env` **na mesma pasta do `.exe`**
4. Variáveis de ambiente `API_URL` / `API_SECRET`

As chaves podem ser escritas em minúsculas (`secret_login=...` também vale).

## Rodar sem gerar o `.exe` (desenvolvimento)

```bash
pip install -r desktop/requirements.txt
```

```bash
python desktop/receita_app.py
```

## Uso

### Entrada
Toda vez que o app abre, ele pede **nome** e **secret** (`SECRET_LOGIN`).
- Até o secret certo ser digitado, as páginas ficam cobertas e o app não chama a API.
- Depois de entrar, o topo mostra **"Bom dia, Fulano!"** (ou boa tarde / boa noite).
- O botão **Secret**, no canto, troca de usuário.
- No painel lateral, embaixo, aparecem a versão da API e quantas sessões cada certificado tem. Se a API estiver
  desatualizada, o app avisa o que rodar na VM.

Navegação pelo painel lateral: **Sessões · Reservas**. A página aberta se atualiza sozinha a cada 5 segundos.

### Página Sessões
Cada certificado aparece com a contagem (livres, ocupadas, inativas, sem login) e um cartão por sessão:

| Cartão | Botões |
|---|---|
| **Livre** (verde) | Logar (de novo) · Verificar · **Usar** |
| **Ocupada** (azul): mostra a automação, desde quando e quando vence | **Liberar** (só se a automação travou) |
| **Com você**: você está usando pelo "Usar" | **Devolver** |
| **Inativa** (vermelho): o motivo aparece no cartão | **Logar** · Verificar |
| **Sem login** | **Logar** |

**Login.** A barra **Login em andamento** fica no topo da página, com **Capturar sessão** e **Cancelar**.
- **Logar pendentes** (no topo, ou no cabeçalho de um certificado) loga em sequência as sessões **inativas ou sem
  login**: sessão 1 do certificado 1, sessão 2 do certificado 1... depois todas do certificado 2, e assim por diante.
- **Logar** num cartão faz só aquela sessão.

Cada sessão é um login independente:
1. O app abre um Chrome **limpo** (perfil novo) na página de autorizações. A barra mostra qual certificado e
   qual sessão.
2. Faça o login gov.br com o certificado indicado.
3. Com a página *Minhas Autorizações de Acesso* aberta, clique em **Capturar sessão**.
4. O app confere o CNPJ logado, envia para a sessão escolhida e a API testa na hora.
   - **Deu certo:** o Chrome fecha, e a sequência abre a próxima sessão.
   - **Não deu:** o Chrome continua aberto para tentar de novo ou **Cancelar**. Cancelar encerra a sequência.
5. Se você logar com outro certificado, o app oferece salvar o login na próxima sessão pendente daquele certificado.
6. No fim, o app **verifica de novo** os certificados que logou. Se algum login novo derrubou uma sessão anterior
   do mesmo certificado, ele avisa.

**Usar sessão.** Reserva a sessão na API (ela fica **ocupada** por "Seu nome (app, máquina)") e abre um Chrome já
logado, direto na página de autorizações.
- Enquanto o Chrome está aberto, o app renova a reserva sozinho.
- Ao **fechar o Chrome**, clicar em **Devolver** ou fechar o app, a sessão é devolvida.

**Outros botões.**
- **Verificar** (sessão), **Verificar certificado** e **Verificar todas**: a API abre a página com a sessão e
  confere se ela está ativa. As ocupadas não são verificadas.

### Página Reservas
- Mostra as sessões em uso: certificado, sessão, automação, desde quando, há quanto tempo e quando vence.
- Mostra também as automações **esperando** uma sessão livre, na ordem da fila.
- **Liberar selecionada** tira a reserva de uma automação travada. A sessão é verificada antes de voltar a
  ser entregue. Se a reserva for sua, o botão devolve.
