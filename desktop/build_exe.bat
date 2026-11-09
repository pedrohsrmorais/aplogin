@echo off
:: ============================================================
:: build_exe.bat  —  gera entrega\receita_app.exe (Windows)
:: Requer Python 3.10+ no PATH. Rode dentro da pasta desktop\.
::
:: Antes, crie desktop\.env (copie de .env.example):
::     API_URL=http://192.168.1.100:3068
::     API_SECRET=<o mesmo API_SECRET do .env da API>
::     SECRET_LOGIN=<senha de entrada do app>
:: Esses valores vao DENTRO do .exe (o SECRET_LOGIN so como hash).
:: ============================================================
setlocal
cd /d "%~dp0"

if not exist ".env" (
    echo [AVISO] desktop\.env nao encontrado: sem SECRET_LOGIN e API_SECRET o .exe fica bloqueado.
)

if not exist ".venv\Scripts\python.exe" (
    echo [1] Criando ambiente virtual .venv ...
    python -m venv .venv || (echo [ERRO] Python 3.10+ nao encontrado no PATH & pause & exit /b 1)
)

echo [2] Instalando dependencias ...
".venv\Scripts\python.exe" -m pip install --quiet --upgrade pip
".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt pyinstaller || (echo [ERRO] pip falhou & pause & exit /b 1)

echo [3] Gerando o executavel ...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean receita_app.spec || (echo [ERRO] PyInstaller falhou & pause & exit /b 1)

if not exist "entrega" mkdir entrega
copy /Y "dist\receita_app.exe" "entrega\receita_app.exe" >nul

echo.
echo ============================================================
echo  PRONTO: desktop\entrega\receita_app.exe
echo  Copie so o .exe para as maquinas do time (precisam do Google Chrome).
echo  Para trocar a configuracao sem rebuild: .env ao lado do .exe (API_URL, API_SECRET, SECRET_LOGIN).
echo ============================================================
pause
