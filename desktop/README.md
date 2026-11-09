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
   ```

2. Dentro da pasta `desktop\`, rode o build (ou dê dois cliques no arquivo):

   ```bash
   build_exe.bat
   ```

3. O executável fica em `desktop\entrega\receita_app.exe`. As máquinas do time precisam só dele e do
   **Google Chrome**. Não precisam de Python.

Os valores do `desktop\.env` vão **para dentro do `.exe`**. Sem o `.env`, o `.exe` usa
`http://192.168.1.100:3068` e pede o secret na primeira vez que abre.

## Trocar a API sem gerar o `.exe` de novo

O app procura a configuração nesta ordem (a última que existir vale):

1. Padrão: `API_URL=http://192.168.1.100:3068`
2. O que foi embutido no build (`desktop\.env`)
3. Um arquivo `.env` **na mesma pasta do `.exe`**
4. Variáveis de ambiente `API_URL` / `API_SECRET`

O botão **⚙ Secret** do app pede o secret e grava no `.env` ao lado do `.exe`.

## Rodar sem gerar o `.exe` (desenvolvimento)

```bash
pip install -r desktop/requirements.txt
```

```bash
python desktop/receita_app.py
```

## Uso

A barra **Login em andamento**, no topo, aparece em todas as abas.

### Aba Sessões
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
