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

- **Logar** / **Logar inativos**: abre um Chrome limpo na página de autorizações. Faça o login gov.br
  com o certificado indicado. Quando a página *Minhas Autorizações* abre, o app captura a sessão,
  confere o CNPJ logado e envia para a API. A API testa a sessão na hora e o app mostra o resultado.
- **Verificar** / **Verificar todas**: a API abre a página com a sessão e confere se está ativa.
- **CNPJ → Consultar**: em qual certificado o CNPJ aparece em *Recebidas*, com a empresa, a validade e a situação.
