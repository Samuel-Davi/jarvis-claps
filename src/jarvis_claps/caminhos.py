"""Pasta dos dados: config.toml, .env, voices/, agenda.toml, bancos SQLite, debug_audio/...

É a raiz do repositório, não a do pacote. Com o pacote instalado fora do repositório
(`pip install .`), aponte-a com JARVIS_CLAPS_RAIZ."""

import os
from pathlib import Path

RAIZ = Path(os.environ.get("JARVIS_CLAPS_RAIZ") or Path(__file__).resolve().parents[2]).expanduser()
