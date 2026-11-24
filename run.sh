#!/bin/bash
# run.sh : lance l'application depuis la racine du projet.
set -euo pipefail

if [ -t 1 ]; then clear; fi

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$PROJECT_DIR"

PYTHON_BIN="$(command -v python3.12 || command -v python3 || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "Erreur : Python 3 introuvable (python3.12 recommandé)." >&2
  exit 1
fi

wanted_version="$("$PYTHON_BIN" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"

# Crée le venv si absent
if [ ! -d ".venv" ]; then
  "$PYTHON_BIN" -m venv .venv
fi

# Recrée le venv uniquement si sa version diffère de l'interpréteur choisi
venv_version="$(.venv/bin/python -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')"
if [ "$venv_version" != "$wanted_version" ]; then
  echo "Venv Python $venv_version != $wanted_version : recréation..."
  rm -rf .venv
  "$PYTHON_BIN" -m venv .venv
fi

# Installe les dépendances uniquement si requirements.txt a changé
REQ_HASH="$(shasum -a 256 requirements.txt | cut -d' ' -f1)"
STAMP=".venv/.requirements.sha256"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$REQ_HASH" ]; then
  echo "Installation des dépendances..."
  .venv/bin/python -m pip install -r requirements.txt
  echo "$REQ_HASH" > "$STAMP"
fi

mkdir -p data/logs

echo "Using Python: $(.venv/bin/python -V)"
.venv/bin/python -c "import PySide6; print('PySide6 OK:', PySide6.__version__)"

exec .venv/bin/python -m app.main
