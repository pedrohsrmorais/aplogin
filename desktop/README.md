# App desktop — Sessões da Receita

`receita_app.py` é o app do time: mostra se a sessão de cada um dos 9 certificados está
ativa na API, faz o login (o operador resolve o gov.br no Chrome e o app envia a sessão)
e consulta em qual certificado um CNPJ está autorizado.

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
  Dá para navegar pelo painel lateral, mas não aparece nada.
- Depois de entrar, o topo mostra **"Bom dia, Fulano!"** (ou boa tarde / boa noite).
  As buscas feitas por você aparecem na Fila com o seu nome.
- O botão **Secret** no canto troca de usuário.
- No painel lateral, embaixo, aparecem a versão do app e a da API. Se forem diferentes, o app avisa ao entrar:
  - **"API desatualizada"** (a API é mais antiga que o app): mostra o que rodar na VM (`git pull origin portal-receita`
    e `docker compose up -d --build`);
  - **"App desatualizado"** (a API é mais nova que o app): gere o `.exe` de novo com o `build_exe.bat` (ou faça
    `git pull origin portal-receita` se roda pelo Python). Telas e opções novas só aparecem no app atualizado.

Navegação pelo painel lateral: **Sessões · CNPJs · Procurar · Fila**.

### Aba Sessões
A barra **Login em andamento**, com **Capturar sessão** e **Cancelar**, fica no topo desta aba.
- **Logar** (ou **Logar inativos**, que faz todos em sequência): abre um Chrome limpo na página de autorizações.
  1. Faça o login gov.br com o certificado indicado na barra.
  2. Com a página *Minhas Autorizações de Acesso* aberta, clique em **Capturar sessão**.
     Esse botão só fica ativo durante um login.
  3. O app confere o CNPJ logado, envia a sessão para a API e a API testa na hora.
     - **Deu certo:** o Chrome fecha (e o "Logar inativos" abre o próximo).
     - **Não deu:** o Chrome continua aberto para tentar de novo ou **Cancelar**.
- **Usar sessão** (só nos ativos): abre um Chrome **já logado** com a sessão salva, direto na página de autorizações.
- **Verificar** / **Verificar todas**: a API abre a página com a sessão e confere se ela está ativa.

### Aba CNPJs
É o espelho de todos os CNPJs/CPFs das abas *Recebidas* de todos os certificados, mais os que foram
procurados e não encontrados.
- A busca filtra na hora, por CNPJ (só os números já servem) ou pelo nome da empresa ou do certificado.
- Cada linha mostra o certificado, a validade, a situação, quando a lista foi lida e a última busca.
- **Procurar de novo (forçado) os selecionados**: manda as linhas marcadas para a fila.
- **Buscar todos os CNPJs...**: abre um modal com **Buscar de todas as sessões** marcado por padrão.
  Desmarque para escolher os certificados. Cada certificado vira um job na Fila, que lê a aba *Recebidas*
  inteira (todos os CNPJs/CPFs, validade e situação). Quando termina, a aba CNPJs atualiza sozinha.

### Aba Procurar
- Cole vários CNPJs/CPFs (um por linha, ou separados por vírgula/espaço) ou **Importar arquivo** (.txt/.csv).
- **Colocar na fila**: cada documento vira um job, e os resultados aparecem conforme ficam prontos.
- **Forçar** (marcado por padrão): relê os certificados agora, em vez de usar a última leitura.
  Use para conferir "de verdade".
- Para a rotina da manhã: cole ou importe a lista toda de uma vez. Os jobs da mesma leva compartilham a leitura
  de cada certificado, então mesmo centenas de CNPJs custam uma leitura de cada certificado.

### Aba Fila
- Mostra a fila da API em tempo real (de todos os usuários): na fila (com posição), rodando (com progresso),
  concluídos e erros.
- **Limpar concluídos** tira da lista os jobs que já terminaram.

### Página RPA Proc
É a etapa final do robô `rpa_proc_eletronica` (procurações *Recebidas*), feita pela API com as sessões do aplogin.
- **Painel**
  - **RPA ligado/desligado.**
  - **Modo:**
    - **Simulação:** não grava nem valida; compara cada procuração com o banco.
    - **Produção:** grava em `cnpj_certificados`.
  - **Validar 'Em Análise':** só CNPJ e só em Produção.
  - **Janela de horário** e **intervalo** entre execuções.
  - **Fases, certificados, proteção de serviços** e valor da coluna `origem`.
  - **Estado atual:** certificado, fase e item em andamento, contadores, próxima execução, banco e OCR.
  - **Executar agora** (opção "reprocessar tudo") e **Parar**.
- **Execuções:** histórico com os contadores de cada execução. Duplo clique abre os resultados dela.
- **Eventos:** tudo que rolou ou está rolando, ao vivo. Filtra por execução, nível (ação, simulação,
  aviso, erro) e texto. Duplo clique mostra o evento completo.
- **Resultados:** cada procuração processada, com os serviços, a data da procuração e o que aconteceu
  no banco: gravado, inseriria, atualizaria (quais campos) ou igual. Clicar mostra a linha completa.

- **Gravar selecionados no banco...** (em *Resultados* de uma **simulação**)
  - Marque os itens (Ctrl ou Shift para vários) e clique no botão.
  - A prévia mostra o que vai mudar agora em cada um. Clicar num item mostra os campos: no banco agora → vai ficar.
  - Mostra também os **conflitos**: linhas que mudaram no banco depois da simulação.
  - Ao confirmar, grava. Os itens ficam marcados como "✓ GRAVADO à mão por Fulano", e tudo entra na sub-aba
    *Desfazer*.
  - O Validar do portal não é feito por aqui.
- **Desfazer:** cada execução em produção e cada "gravar selecionados" vira um diário.
  - Escolha um diário para ver as gravações. Clicar numa mostra cada campo: como era → como ficou.
  - **Desfazer selecionadas...** ou **Desfazer tudo...** sempre mostram uma prévia antes:
    - linhas que voltam ao que eram;
    - linhas que são apagadas (tinham sido inseridas);
    - **conflitos** (a linha mudou depois do aplogin e fica como está).
  - **Salvar SQL de desfazer...** gera o script para rodar no SQL Editor do Supabase, sem o aplogin.
- **Logs:** log técnico de **tudo** que roda na API, ao vivo. Inclui:
  - o passo a passo do RPA: página aberta, aba, filtro, paginação, modal, por qual via o PDF chegou, método de
    leitura (fitz, pypdf ou OCR) e quantos caracteres, tempo de cada etapa;
  - cada SELECT, UPSERT e UPDATE no banco, com o resultado;
  - as sessões, a fila de buscas e o servidor.

  Filtra por nível (tudo, info, avisos, erros), módulo e texto. Erros trazem o **traceback completo** (⚠).
  Os do RPA trazem o **print e o HTML** do que o navegador sem tela via no momento (📎, botão
  "Ver print do erro"; o HTML pode ser salvo pela janela de detalhe). O mesmo log fica em `/data/logs/api.log`
  na VM, com rotação de 5 arquivos de 5 MB.

Para a troca do robô antigo:
1. Deixe o RPA ligado em **Simulação** junto com o antigo.
2. Confira em Resultados se as procurações aparecem como **"igual ao banco"**.
3. Só depois passe para **Produção**.

