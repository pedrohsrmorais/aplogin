@echo off
:: ============================================================
:: build_exe.bat  —  Gera abre_ecac.exe com PyInstaller
:: Rode este .bat UMA VEZ na máquina de build (Windows).
:: Requer: Python 3.10+ no PATH
:: ============================================================

echo.
echo ====================================================
echo  BUILD: abre_ecac.exe
echo ====================================================
echo.

:: 1. Cria e ativa virtualenv isolado
if exist ".venv" (
    echo [*] Removendo venv antigo...
    rmdir /s /q .venv
)

echo [1] Criando virtualenv...
python -m venv .venv
if errorlevel 1 (
    echo [ERRO] Falhou ao criar venv. Verifique se Python 3.10+ esta no PATH.
    pause & exit /b 1
)

call .venv\Scripts\activate.bat

:: 2. Instala dependências
echo.
echo [2] Instalando dependencias...
pip install --upgrade pip --quiet
pip install playwright pyinstaller --quiet
if errorlevel 1 (
    echo [ERRO] Falhou ao instalar dependencias.
    pause & exit /b 1
)

:: 3. Baixa os binários do Playwright (Chromium não é necessário — usamos o Chrome do sistema)
::    Mas o playwright precisa dos drivers de browser para o módulo funcionar.
echo.
echo [3] Instalando drivers Playwright...
playwright install chromium
if errorlevel 1 (
    echo [AVISO] playwright install chromium falhou — continuando assim mesmo.
)

:: 4. Descobre onde estão os dados do playwright dentro do venv
::    para empacotar junto no exe
for /f "delims=" %%i in ('python -c "import playwright; import os; print(os.path.dirname(playwright.__file__))"') do set PW_DIR=%%i
echo [*] Playwright encontrado em: %PW_DIR%

:: 5. Gera o executável com PyInstaller
echo.
echo [4] Gerando executavel com PyInstaller...

pyinstaller ^
    --onefile ^
    --console ^
    --name "abre_ecac" ^
    --add-data "%PW_DIR%;playwright" ^
    --hidden-import "playwright" ^
    --hidden-import "playwright.sync_api" ^
    --hidden-import "playwright._impl._api_types" ^
    --hidden-import "playwright._impl._browser" ^
    --hidden-import "playwright._impl._browser_context" ^
    --hidden-import "playwright._impl._page" ^
    --hidden-import "playwright._impl._connection" ^
    --hidden-import "playwright._impl._driver" ^
    --hidden-import "greenlet" ^
    --hidden-import "pyee" ^
    abre_ecac.py

if errorlevel 1 (
    echo.
    echo [ERRO] PyInstaller falhou. Veja mensagens acima.
    pause & exit /b 1
)

:: 6. Copia o exe para pasta de entrega
if not exist "entrega" mkdir entrega
copy /Y "dist\abre_ecac.exe" "entrega\abre_ecac.exe"

echo.
echo ====================================================
echo  PRONTO!
echo  Arquivo gerado: entrega\abre_ecac.exe
echo.
echo  Para usar em outro Windows:
echo    1. Copie abre_ecac.exe
echo    2. Coloque biscoitos.json na mesma pasta
echo    3. Execute abre_ecac.exe
echo ====================================================
echo.
pause