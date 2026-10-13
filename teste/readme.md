=====================================================
  abre_ecac.exe  —  Abridor de sessão eCAC
=====================================================

COMO USAR (máquina de destino — Windows)
-----------------------------------------
1. Coloque estes dois arquivos na mesma pasta:
      abre_ecac.exe
      biscoitos.json

2. Dê dois cliques em  abre_ecac.exe

3. O programa vai:
      - Fechar qualquer Chrome aberto
      - Abrir um novo Chrome já autenticado no eCAC
      - Manter o Chrome aberto até você fechar


COMO GERAR O .EXE (máquina de build — Windows)
------------------------------------------------
Pré-requisitos:
  - Python 3.10 ou mais novo no PATH
  - Acesso à internet (para baixar pacotes)

Passos:
  1. Coloque estes arquivos juntos numa pasta:
        abre_ecac.py
        build_exe.bat

  2. Dê dois cliques em  build_exe.bat
     (ou rode num terminal: build_exe.bat)

  3. Aguarde — pode levar alguns minutos na primeira vez.

  4. O executável estará em:
        entrega\abre_ecac.exe

  5. Copie  abre_ecac.exe  para a máquina de destino.


REQUISITOS DA MÁQUINA DE DESTINO
----------------------------------
  - Windows 10 ou 11
  - Google Chrome instalado (qualquer versão recente)
  - NÃO precisa de Python
  - NÃO precisa instalar nada a mais


ESTRUTURA DE PASTA NO DESTINO
-------------------------------
  minha_pasta\
    abre_ecac.exe       ← o executável
    biscoitos.json      ← cookies da sessão (atualizar quando expirar)
    _chrome_profile_ecac\   ← criado automaticamente, pode ignorar


ERROS COMUNS
-------------
"biscoitos.json não encontrado"
  → O arquivo deve estar na mesma pasta do .exe

"Sessão expirada — redirecionado para login"
  → Os cookies expiraram. Gere um novo biscoitos.json.

"Chrome não respondeu na porta de debug"
  → Outro Chrome pode estar aberto. Feche todos e tente de novo.
  → Ou a porta 9222 está em uso por outro programa.

"Chrome não encontrado"
  → Instale o Google Chrome no computador.
=====================================================