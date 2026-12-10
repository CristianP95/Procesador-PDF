@echo off
setlocal
REM Procesador PDF - inicia la aplicacion. La primera vez crea el entorno e instala dependencias.
cd /d "%~dp0"
title Procesador PDF

REM No ejecutar programas de la carpeta actual con el nombre de python/py (secuestro de binarios)
set "NoDefaultCurrentDirectoryInExePath=1"

REM 1) Buscar Python (lanzador "py" o "python" real, no el atajo de Microsoft Store)
set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
    python -c "import sys" >nul 2>&1 && set "PY=python"
)
for %%P in (python3 python3.13 python3.12 python3.11 python3.10) do if not defined PY ( %%P -c "import sys" >nul 2>&1 && set "PY=%%P" )
if not defined PY (
    echo.
    echo [ERROR] No se encontro Python en este equipo.
    echo Instale Python 3.10 o superior desde https://www.python.org/downloads/
    echo y marque la casilla "Add python.exe to PATH" durante la instalacion.
    goto :fallo
)
%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)"
if errorlevel 1 (
    echo [ERROR] Se necesita Python 3.10 o superior. Version encontrada:
    %PY% --version
    goto :fallo
)

REM 2) Crear el entorno virtual si no existe. Si cambiaron las dependencias se crea de nuevo,
REM    para no conservar paquetes que ya no se usan (ocupan espacio).
if exist ".venv\Scripts\python.exe" (
    fc /b requirements.lock ".venv\.instalado" >nul 2>&1
    if errorlevel 1 (
        echo Actualizando el entorno: se borra el anterior...
        rmdir /s /q .venv
    )
)
if not exist ".venv\Scripts\python.exe" (
    echo Creando entorno virtual...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] No se pudo crear el entorno virtual.
        goto :fallo
    )
)

REM 3) Instalar dependencias (se repite si cambia requirements.lock)
fc /b requirements.lock ".venv\.instalado" >nul 2>&1
if errorlevel 1 (
    echo Instalando dependencias, puede tardar unos minutos...
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(0 if sys.version_info[:2] in ((3,12),(3,13)) else 1)"
    if errorlevel 1 (
        echo [AVISO] Las versiones verificadas de requirements.lock son para Python 3.12 o 3.13.
        echo Con esta version de Python se instalan sin verificacion de hash.
        ".venv\Scripts\python.exe" -m pip install -e ".[gui]"
    ) else (
        ".venv\Scripts\python.exe" -m pip install --require-hashes --no-deps --only-binary=:all: -r requirements.lock
    )
    if errorlevel 1 (
        echo [ERROR] Fallo la instalacion de dependencias. Revise su conexion a Internet.
        goto :fallo
    )
    copy /y requirements.lock ".venv\.instalado" >nul
)

REM 4) Abrir la aplicacion (el codigo se usa directamente desde la carpeta src)
set "PYTHONPATH=%~dp0src"
echo Abriendo Procesador PDF...
".venv\Scripts\python.exe" -m procesador_pdf %*
if errorlevel 1 (
    echo.
    echo [ERROR] La aplicacion termino con un error. El detalle esta arriba.
    goto :fallo
)
exit /b 0

:fallo
echo.
echo Copie el texto de esta ventana y envielo para revisarlo.
pause
exit /b 1
