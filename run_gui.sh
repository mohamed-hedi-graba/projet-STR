#!/usr/bin/env bash
# Interface de démonstration : compile A et C, lance les trois nœuds et sert la page
# sur http://localhost:8080. Ctrl+C arrête tout.
#
#   ./run_gui.sh
#
# Au premier lancement, le script crée .venv et installe les dépendances du nœud B.
# Pour utiliser un autre Python : PYTHON=/chemin/vers/python ./run_gui.sh
set -euo pipefail
cd "$(dirname "$0")"

PY=${PYTHON:-.venv/bin/python}
if [ ! -x "$PY" ]; then
    echo "Premier lancement : création de .venv..."
    python3 -m venv .venv
    PY=.venv/bin/python
fi
if ! "$PY" -c "import lightgbm, numpy, scipy" 2>/dev/null; then
    echo "Installation des dépendances du nœud B (une seule fois)..."
    "$PY" -m pip install -q -r node_b_ai/requirements.txt
fi

exec "$PY" demo/server.py
