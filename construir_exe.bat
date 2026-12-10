@echo off
setlocal
REM Genera dist\ProcesadorPDF\ProcesadorPDF.exe (no necesita Python para ejecutarse).
cd /d "%~dp0"
title Construir Procesador PDF

REM No ejecutar programas de la carpeta actual con el nombre de python/py (secuestro de binarios)
set "NoDefaultCurrentDirectoryInExePath=1"

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY ( python -c "import sys" >nul 2>&1 && set "PY=python" )
for %%P in (python3 python3.12 python3.13) do if not defined PY ( %%P -c "import sys" >nul 2>&1 && set "PY=%%P" )
if not defined PY ( echo [ERROR] No se encontro Python. & goto :fallo )
%PY% -c "import sys; sys.exit(0 if sys.version_info[:2] in ((3,12),(3,13)) else 1)"
if errorlevel 1 (
    echo [ERROR] Para construir se necesita Python 3.12 o 3.13 ^(las versiones de requirements-build.lock^). Encontrado:
    %PY% --version
    goto :fallo
)

REM Si cambiaron las dependencias se crea el entorno de nuevo (sin paquetes sobrantes)
copy /b requirements.lock + requirements-build.lock "%TEMP%\pp_deps.txt" >nul
if exist ".venv-build\Scripts\python.exe" (
    fc /b "%TEMP%\pp_deps.txt" ".venv-build\.instalado" >nul 2>&1
    if errorlevel 1 (
        echo Actualizando el entorno de construccion...
        rmdir /s /q .venv-build
    )
)
if not exist ".venv-build\Scripts\python.exe" (
    echo Creando entorno de construccion...
    %PY% -m venv .venv-build || goto :fallo
)
set "VPY=.venv-build\Scripts\python.exe"
REM Versiones exactas verificadas por hash SHA-256 (requirements-build.lock). La lista es completa:
REM --no-deps evita los paquetes opcionales de PyMuPDF que no se usan.
"%VPY%" -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements-build.lock || goto :fallo
copy /y "%TEMP%\pp_deps.txt" ".venv-build\.instalado" >nul

REM Datos de OCR (espanol e ingles, version rapida) para incluirlos en el ejecutable.
REM Se descargan de una version fija del repositorio y se comprueba su hash SHA-256.
set "TESSDATA_URL=https://github.com/tesseract-ocr/tessdata_fast/raw/87416418657359cb625c412a48b6e1d6d41c29bd"
if not exist "tessdata" mkdir tessdata
call :ocr spa 6f2e04d02774a18f01bed44b1111f2cd7f3ba7ac9dc4373cd3f898a40ea6b464 || goto :fallo
call :ocr eng 7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2 || goto :fallo

echo Construyendo el ejecutable...
"%VPY%" -m PyInstaller --noconfirm --clean ProcesadorPDF.spec || goto :fallo

REM Tamano de la carpeta y archivo .zip para distribuir
for /f "usebackq delims=" %%V in (`"%VPY%" -c "import sys; sys.path.insert(0, 'src'); from procesador_pdf import __version__; print(__version__)"`) do set "VER=%%V"
set "ZIP=dist\ProcesadorPDF-v%VER%-windows.zip"
if exist "%ZIP%" del /q "%ZIP%"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\ProcesadorPDF' -DestinationPath '%ZIP%' -CompressionLevel Optimal"
powershell -NoProfile -Command "$c=(Get-ChildItem -Recurse 'dist\ProcesadorPDF' | Measure-Object Length -Sum).Sum; $z=(Get-Item '%ZIP%').Length; 'Carpeta: {0:N1} MB   Zip: {1:N1} MB' -f ($c/1MB), ($z/1MB)"

echo.
echo Listo: %CD%\dist\ProcesadorPDF\ProcesadorPDF.exe
echo        %CD%\dist\ProcesadorPDF\ProcesadorPDF-cli.exe (linea de comandos)
echo        %CD%\%ZIP%
echo Puede copiar la carpeta dist\ProcesadorPDF a cualquier PC con Windows.
pause
exit /b 0

:ocr
REM %1 = idioma, %2 = SHA-256 esperado
set "TD=tessdata\%~1.traineddata"
if not exist "%TD%" (
    echo Descargando datos de OCR: %~1...
    curl -L -f -o "%TD%" "%TESSDATA_URL%/%~1.traineddata"
    if errorlevel 1 (
        del /q "%TD%" >nul 2>&1
        echo [ERROR] No se pudo descargar %~1.traineddata. Revise la conexion a Internet.
        exit /b 1
    )
)
set "HASH="
for /f "usebackq delims=" %%H in (`powershell -NoProfile -Command "(Get-FileHash -Algorithm SHA256 -LiteralPath '%TD%').Hash"`) do set "HASH=%%H"
if /i not "%HASH%"=="%~2" (
    del /q "%TD%" >nul 2>&1
    echo [ERROR] El archivo %~1.traineddata no supero la verificacion de integridad SHA-256.
    echo   Esperado:   %~2
    echo   Calculado:  %HASH%
    echo   El archivo descargado puede estar danado o haber sido alterado. Se borro; vuelva a intentarlo.
    exit /b 1
)
echo Datos de OCR %~1 verificados ^(SHA-256 correcto^).
exit /b 0

:fallo
echo.
echo [ERROR] La construccion fallo. Copie el texto de esta ventana y envielo.
pause
exit /b 1
