#!/usr/bin/env bash
set -e

if [ -x ".venv/bin/python" ]; then
    PYTHON_EXE=".venv/bin/python"
elif [ -x "venv/bin/python" ]; then
    PYTHON_EXE="venv/bin/python"
else
    PYTHON_EXE="python3"
fi

echo "Starting Calindar on http://127.0.0.1:5000 ..."
exec "$PYTHON_EXE" app.py
