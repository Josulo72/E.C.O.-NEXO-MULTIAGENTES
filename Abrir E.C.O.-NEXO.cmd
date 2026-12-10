@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import sys, tkinter; sys.exit(sys.version_info < (3,10))" >nul 2>nul
if errorlevel 1 goto python
py -3 -X utf8 desktop.py
goto fin
:python
python -c "import sys, tkinter; sys.exit(sys.version_info < (3,10))" >nul 2>nul
if errorlevel 1 goto instalar
python -X utf8 desktop.py
goto fin
:instalar
echo Instala Python 3.12 con Tcl/Tk desde https://www.python.org/downloads/windows/
echo Despues vuelve a abrir este archivo.
pause
exit /b 1
:fin
if errorlevel 1 (
    pause
    exit /b 1
)
