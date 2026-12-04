"""statusLine do Claude Code: grava o uso dos limites de 5 h e semanal para o Jarvis (C7).

Instalação (em ~/.claude/settings.json):
    "statusLine": {"type": "command",
                   "command": "/usr/bin/python3 -I /caminho/hooks/claude_statusline.py"}

O Claude Code passa no stdin um JSON da sessão; daqui só saem rate_limits.five_hour e
rate_limits.seven_day ({used_percentage 0–100, resets_at em epoch s}), que só existem para
assinantes Pro/Max e depois da primeira resposta da sessão (cada janela pode faltar).
Grava de forma atômica em ~/.cache/jarvis-claps/uso_claude.json (ou JARVIS_USO_CLAUDE):
{five_hour, seven_day, atualizado}, modo 0600. Junta por janela com a gravada (que vale até o
resets_at): janela mais nova vence; na mesma, o maior uso. Imprime "5h 23% · sem 41%" ou nada.
Qualquer erro: nada impresso, exit 0, o arquivo fica como estava. Só stdlib."""

import json
import math
import os
import sys
import tempfile
import time
from pathlib import Path

JANELAS = ("five_hour", "seven_day")
ROTULOS = {"five_hour": "5h", "seven_day": "sem"}
LIMITE_STDIN = 8_000_000
LIMITE_ARQUIVO = 64_000
EPOCH_MIN = 1_577_836_800  # 2020-01-01
FOLGA_FUTURO = 8 * 86400  # a janela semanal renova em no máximo 7 dias


def caminho() -> Path:
    v = os.environ.get("JARVIS_USO_CLAUDE")
    if v:
        return Path(v)
    return Path.home() / ".cache" / "jarvis-claps" / "uso_claude.json"


def _numero(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def janela_valida(j, agora: float) -> dict | None:
    """{used_percentage, resets_at} validado (0–100; resets_at entre 2020 e agora + 8 dias)."""
    if not isinstance(j, dict):
        return None
    p, r = j.get("used_percentage"), j.get("resets_at")
    if not (_numero(p) and 0 <= p <= 100 and _numero(r) and EPOCH_MIN <= r <= agora + FOLGA_FUTURO):
        return None
    return {"used_percentage": p, "resets_at": int(r)}


def extrair(dados, agora: float) -> dict:
    """Só as janelas válidas de rate_limits; o resto do stdin é ignorado."""
    rl = dados.get("rate_limits") if isinstance(dados, dict) else None
    if not isinstance(rl, dict):
        return {}
    saida = {}
    for nome in JANELAS:
        j = janela_valida(rl.get(nome), agora)
        if j is not None:
            saida[nome] = j
    return saida


def ler_gravado(arq: Path, agora: float) -> dict:
    """Janelas gravadas que ainda não renovaram; {} se não houver arquivo ou for inválido."""
    try:
        with open(arq, "rb") as f:
            dados = json.loads(f.read(LIMITE_ARQUIVO))
    except Exception:  # inclui RecursionError de um arquivo malformado: o hook regrava por cima
        return {}
    if not isinstance(dados, dict):
        return {}
    saida = {}
    for nome in JANELAS:
        j = janela_valida(dados.get(nome), agora)
        if j is not None and j["resets_at"] > agora:
            saida[nome] = j
    return saida


MESMA_JANELA_S = 300  # resets_at de sessões diferentes para a mesma janela


def juntar(antigas: dict, novas: dict) -> dict:
    """Por janela: a de resets_at mais novo vence; na mesma janela fica o maior uso, porque ele só
    sobe dentro dela (uma sessão parada há horas não faz o número regredir)."""
    saida = dict(antigas)
    for nome, nova in novas.items():
        velha = antigas.get(nome)
        if velha is None or nova["resets_at"] > velha["resets_at"] + MESMA_JANELA_S:
            saida[nome] = nova
        elif nova["resets_at"] >= velha["resets_at"] - MESMA_JANELA_S:
            if nova["used_percentage"] > velha["used_percentage"]:
                saida[nome] = nova
    return saida


def gravar(arq: Path, janelas: dict, agora: float) -> None:
    if not arq.parent.is_dir():
        arq.parent.mkdir(mode=0o700, parents=True)
        os.chmod(arq.parent, 0o700)  # o umask pode ter tirado bits; um diretório existente fica como está
    fd, tmp = tempfile.mkstemp(prefix=".uso_claude.", suffix=".tmp", dir=arq.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:  # mkstemp já cria com 0600
            json.dump({**janelas, "atualizado": agora}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, arq)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _pct(v: float) -> int:
    return int(v + 0.5)


def linha(janelas: dict) -> str:
    return " · ".join(f"{ROTULOS[n]} {_pct(janelas[n]['used_percentage'])}%"
                      for n in JANELAS if n in janelas)


def main() -> None:
    agora = time.time()
    arq = caminho()
    try:
        novas = extrair(json.loads(sys.stdin.buffer.read(LIMITE_STDIN)), agora)
    except Exception:
        novas = {}
    antigas = ler_gravado(arq, agora)
    janelas = juntar(antigas, novas)
    if janelas != antigas:  # nada novo: não regrava (o "atualizado" continua o da última mudança)
        gravar(arq, janelas, agora)
    texto = linha(janelas)
    if texto:
        print(texto)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        pass
    sys.exit(0)
