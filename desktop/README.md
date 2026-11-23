# App desktop — Sessões da Receita

`receita_app.py` é o app do time para o **gerenciador de sessões**. Cada certificado tem várias sessões na API
(padrão 5), que as automações reservam, usam e devolvem (ver `api/README.md`). O app:
- mostra o status de cada sessão de cada certificado: livre, ocupada (e por quem), inativa ou sem login;
- faz o login de cada sessão: o operador resolve o gov.br no Chrome e o app envia a sessão para a API.

> Os arquivos `ecac_launcher.*` desta pasta são do fluxo antigo (eCAC) e não fazem parte do app novo.

## Gerar o executável (Windows)

Precisa de Python 3.10+ no PATH, só na máquina que gera o `.exe`.

1. (Opcional) Crie `desktop\.env` a partir do `.env.example`, só com o endereço da API:

   ```
   API_URL=http://192.168.1.100:3068
   ```

   Sem o arquivo, vale esse mesmo endereço. **Nenhum segredo vai no `.exe`**: cada pessoa entra com o e-mail e a
   senha do login central do grupo (apusers). `API_SECRET` e `SECRET_LOGIN` de versões anteriores são ignorados.

2. Dentro da pasta `desktop\`, rode o build (ou dê dois cliques no arquivo):

   ```bash
   build_exe.bat
   ```

3. O executável fica em `desktop\entrega\receita_app.exe`. As máquinas do time precisam só dele e do
   **Google Chrome**. Não precisam de Python.

Só o `API_URL` vai para dentro do `.exe`. Quem copiar o `.exe` não consegue nada sem um usuário com acesso no apusers.

## Publicar o `.exe` no botão "Download" da web

Quem entra na interface web (`http://<IP da VM>:3068/`) com acesso ao aplogin vê o botão **Download** no topo e
baixa o app dali, sem precisar receber o `.exe` por outro caminho.

A API oferece o arquivo `desktop\entrega\receita_app.exe` **da máquina onde ela roda** (o `docker-compose.yml` monta
essa pasta só para leitura). Então:

- **Build na mesma máquina da API:** basta rodar o `build_exe.bat`. O `.exe` novo já sai para o Download, sem
  reiniciar nada.
- **Build em outra máquina:** copie o `receita_app.exe` para a pasta `desktop\entrega\` do aplogin na máquina da API.

Sem o arquivo lá, o botão aparece desligado com o aviso "ainda não foi publicado". Cada download vai para o
histórico da pessoa no apusers (ação `baixar_app`).

## Trocar a API sem gerar o `.exe` de novo

O app procura a configuração nesta ordem (a última que existir vale):

1. Padrão: `API_URL=http://192.168.1.100:3068`
2. O que foi embutido no build (`desktop\.env`)
3. Um arquivo `.env` **na mesma pasta do `.exe`**
4. Variável de ambiente `API_URL`

As chaves podem ser escritas em minúsculas (`api_url=...` também vale).

## Rodar sem gerar o `.exe` (desenvolvimento)

```bash
pip install -r desktop/requirements.txt
```

```bash
python desktop/receita_app.py
```

## Uso

### Entrada (login central)
Toda vez que o app abre, ele pede o **e-mail** e a **senha** do login central do grupo (apusers). O e-mail fica lembrado.
- Até entrar, as páginas ficam cobertas e o app não chama a API.
- **Sem acesso** ao serviço: aparece "Acesso restrito… o pedido foi enviado ao administrador", e o admin aprova nas
  **Pendências** do apusers. **Criar conta**, na própria entrada, manda um cadastro que também fica pendente.
- Depois de entrar, o topo mostra **"Bom dia, Fulano!"**, o e-mail e o **papel** (visualizador, operador ou gestor).
  Botões que o papel não permite ficam desabilitados (ver `api/README.md`).
- O token vale 15 min e é **renovado sozinho** enquanto o app está aberto. Se o admin tirar o acesso ou desativar a
  pessoa, o app avisa e volta para a entrada.
- **Sair**, no canto, devolve as sessões do "Usar sessão" e encerra a sessão. Fechar o app também.

### Tempo de tela e presença
O app conta o tempo em cada página (*Sessões*, *Reservas*) e manda para a API, que repassa ao apusers. Manda também,
a cada minuto, a presença: a página aberta e o que está fazendo, como "Logando 8. Audit · sessão 3" ou "Usando…".
- **Ocioso:** 5 min sem tecla/mouse no app, ou app minimizado. O tempo de tela para de contar.
- As **ações** (logar, verificar, usar, liberar…) a própria API registra; o app não precisa mandar.
- No painel lateral, embaixo, aparecem a versão da API e quantas sessões cada certificado tem. Se a API estiver
  desatualizada, o app avisa o que rodar na VM.

Navegação pelo painel lateral: **Sessões · Reservas · Sessão automática**. As páginas *Sessões* e *Reservas* se
atualizam sozinhas a cada 5 segundos.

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

### Página Sessão automática (em construção)
- **Abrir navegador** abre um Chrome **limpo** (perfil novo) na página *Minhas Autorizações de Acesso* do portal
  da Receita, como no login das sessões.
- Por enquanto é só isso: o app **não captura nem envia nada** para a API.
- Um navegador por vez. Clicar de novo com um aberto pergunta se é para fechar esse e abrir outro limpo.
- **Fechar navegador** fecha o Chrome. Fechar o Chrome direto também vale: o app percebe em alguns segundos.
- Sair ou fechar o app fecha esse navegador.
- O Chrome usa a porta de debug 9350, separada da do login (9333) e da do "Usar sessão" (9400+), para não brigar
  com eles.
