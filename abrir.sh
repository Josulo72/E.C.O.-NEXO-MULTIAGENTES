#!/bin/sh
set -eu
cd "$(dirname "$0")"
if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
    echo "Necesitas Python 3.10 o posterior para abrir el panel. Consulta la instalaciÃ³n en el README."
    exit 1
fi
if [ "$(uname -s)" != "Darwin" ] && ! python3 -c 'import tkinter' 2>/dev/null; then
    echo "Instala el módulo Tk de Python para poder elegir la carpeta. En Debian/Ubuntu: python3-tk."
    exit 1
fi
if python3 -c 'from cryptography.fernet import Fernet' 2>/dev/null; then
    exec python3 desktop.py
fi
venv=".venv"
if [ ! -x "$venv/bin/python" ]; then
    python3 -m venv "$venv" || { echo "En Debian/Ubuntu instala python3-venv y vuelve a abrir."; exit 1; }
fi
if ! "$venv/bin/python" -c 'from cryptography.fernet import Fernet' 2>/dev/null; then
    "$venv/bin/python" -m pip install cryptography
fi
exec "$venv/bin/python" desktop.py
