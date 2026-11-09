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

- **Logar** (ou **Logar inativos**, que faz todos em sequência): abre um Chrome limpo na página de autorizações.
  1. Faça o login gov.br com o certificado indicado na barra "Login em andamento".
  2. Com a página *Minhas Autorizações de Acesso* aberta, clique em **Capturar sessão**.
     Esse botão só fica ativo enquanto há um login em andamento.
  3. O app confere o CNPJ logado, envia a sessão para a API e a API testa na hora.
     - **Deu certo:** o Chrome fecha sozinho e, no "Logar inativos", abre o próximo certificado.
     - **Não deu:** o Chrome continua aberto. Confira a página e clique em **Capturar sessão** de novo,
       ou em **Cancelar**.
- **Usar sessão** (só nos certificados ativos): abre um Chrome **já logado** com a sessão salva na API,
  direto na página de autorizações, para ver os CNPJs na mão. É um Chrome por certificado, separado do Chrome do login.
- **Verificar** / **Verificar todas**: a API abre a página com a sessão e confere se ela está ativa.
- **CNPJ → Consultar**: em qual certificado o CNPJ aparece em *Recebidas*, com a empresa, a validade e a situação.
