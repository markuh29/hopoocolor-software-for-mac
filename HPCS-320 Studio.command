#!/bin/bash
# Doppelklick startet HPCS-320 Studio. Beim ersten Start wird die Python-Umgebung eingerichtet.
cd "$(dirname "$0")"
VENV="$HOME/.venvs/hpcs320"
PY=/usr/local/bin/python3
[ -x "$PY" ] || PY=$(command -v python3)
if [ ! -x "$VENV/bin/python" ]; then
  echo "Richte Python-Umgebung ein (einmalig, ca. 1–2 Minuten) …"
  "$PY" -m venv "$VENV" && "$VENV/bin/pip" install -q --upgrade pip && "$VENV/bin/pip" install -q -r requirements.txt || { echo "Installation fehlgeschlagen"; read -r; exit 1; }
fi
exec "$VENV/bin/python" -W ignore -m hpcs gui
