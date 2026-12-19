#!/bin/sh
# Testes com o microfone falso (nunca o real). Sem argumento: suíte completa (~6 min);
# com um argumento: só esse arquivo (ex.: sh scripts/testar.sh test_palmas_limiar.py).
cd "$(dirname "$0")/.." || exit 1
export JARVIS_SEM_MICROFONE=1
exec .venv/bin/python -I -m unittest discover -s tests ${1:+-p "$1"}
