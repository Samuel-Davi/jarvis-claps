#!/usr/bin/env python3
"""Entrada do jarvis-claps na raiz (o systemd e o README chamam este arquivo). Código: src/jarvis_claps/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from jarvis_claps.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
