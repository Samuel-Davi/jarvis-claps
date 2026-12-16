"""Configuração do jarvis-claps: constantes fixas e leitura/gravação do config.toml."""

from __future__ import annotations

import re
import sys
import tomllib
import urllib.request
from pathlib import Path

HOST = "127.0.0.1"  # fixo de propósito: nunca falar com outra máquina
PASTA = Path(__file__).resolve().parent
CONFIG_PADRAO = PASTA / "config.toml"

# Módulos irmãos (sessao.py, tela.py), mesmo com `python -I` (que não põe a pasta do script no path).
if str(PASTA) not in sys.path:
    sys.path.insert(0, str(PASTA))


# Ignora HTTP_PROXY/HTTPS_PROXY do ambiente: as requisições vão direto ao localhost.
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def carregar_config(caminho: Path) -> dict:
    try:
        with caminho.open("rb") as f:
            cfg = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ValueError(f"{caminho.name}: TOML inválido ({e})") from None
    srv = cfg.get("servidor", {})
    if "host" in srv and srv["host"] != HOST:
        sys.exit(f"Recusado: este script só fala com {HOST} (config tem host={srv['host']!r}).")
    porta = srv.get("porta", 8000)
    if not isinstance(porta, int) or not 1 <= porta <= 65535:
        sys.exit(f"Porta inválida no config: {porta!r}")
    local = caminho.resolve().parent / "comandos.local.toml"
    if local.exists():
        try:
            with local.open("rb") as f:
                extra = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise ValueError(f"{local.name}: TOML inválido ({e})") from None
        fora = [k for k in extra if k not in ("comandos", "pc")]
        if fora:
            raise ValueError(
                f"{local.name} só aceita tabelas [comandos.*] e [pc.bluetooth] "
                f"(fora: {', '.join(fora)})"
            )
        if "pc" in extra:
            _mesclar_pc_local(cfg, extra["pc"], local.name)
        cmds_local = extra.get("comandos")
        if cmds_local is not None:
            if not isinstance(cmds_local, dict):
                raise ValueError(f"{local.name}: [comandos] precisa ser uma tabela")
            comandos = cfg.setdefault("comandos", {})
            if not isinstance(comandos, dict):
                raise ValueError("[comandos] no config precisa ser uma tabela")
            for nome, tabela in cmds_local.items():
                if not isinstance(tabela, dict):
                    raise ValueError(f"{local.name}: [comandos.{nome}] precisa ser uma tabela")
                if nome in comandos:
                    print(f"  ⚠ {local.name} sobrescreve comando: {nome}")
                comandos[nome] = tabela
    return cfg


def _mesclar_pc_local(cfg: dict, pc_local: object, nome: str) -> None:
    """Só [pc.bluetooth] fone = "<MAC>" (fica fora do git). As mensagens de erro nunca
    mostram valores, só nomes de tabela fixos: o MAC não vai para log nem exceção."""
    if (not isinstance(pc_local, dict) or set(pc_local) != {"bluetooth"}
            or not isinstance(pc_local["bluetooth"], dict)):
        raise ValueError(f"{nome}: [pc] só aceita a subtabela [pc.bluetooth]")
    bt = pc_local["bluetooth"]
    if set(bt) != {"fone"} or not isinstance(bt["fone"], str):
        raise ValueError(f"{nome}: [pc.bluetooth] só aceita fone = \"<MAC>\" (texto)")
    pc_cfg = cfg.setdefault("pc", {})
    if not isinstance(pc_cfg, dict):
        raise ValueError("[pc] no config precisa ser uma tabela")
    pc_cfg["bluetooth"] = {"fone": bt["fone"]}


def salvar_valores(caminho: Path, valores: dict[str, float]) -> None:
    """Troca só os números das chaves dadas, preservando comentários e formatação."""
    texto = caminho.read_text(encoding="utf-8")
    for chave, valor in valores.items():
        padrao = re.compile(rf"^(\s*{re.escape(chave)}\s*=\s*)[0-9.]+(.*)$", re.MULTILINE)
        texto, n = padrao.subn(rf"\g<1>{valor:.3f}\g<2>", texto, count=1)
        if n != 1:
            sys.exit(f"Não encontrei a chave {chave!r} no {caminho.name}; nada foi salvo.")
    caminho.write_text(texto, encoding="utf-8")
