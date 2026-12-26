#!/usr/bin/env python3
"""Entrada do servidor MCP na raiz (registrada por caminho nos agentes). Código: src/jarvis_claps/integracoes/."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from jarvis_claps.integracoes.mcp_voz import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
