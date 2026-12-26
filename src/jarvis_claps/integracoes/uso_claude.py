"""Uso dos limites do Claude (5 horas e semanal) falado pelo Jarvis (C7).

O arquivo vem do statusLine do Claude Code (hooks/claude_statusline.py): só os números de
rate_limits.five_hour / seven_day e a hora da gravação. Nada de token nem endpoint interno."""

import json
import math
import os
from datetime import datetime, time
from pathlib import Path

from jarvis_claps.acoes import agenda

SEM_USO = "Ainda não tenho o uso; abra o Claude Code e mande uma mensagem, senhor."
EPOCH_MAX = 4_102_444_800  # 2100: além disso fromtimestamp levanta e derrubaria o turno
VELHO_S = 60 * 60  # dado com mais de 60 min: diz a idade
NOMES = {"five_hour": "limite de 5 horas", "seven_day": "semanal"}
SUJEITOS = {"five_hour": "o limite de 5 horas", "seven_day": "o semanal"}


def caminho_padrao() -> Path:
    v = os.environ.get("JARVIS_USO_CLAUDE")
    if v:
        return Path(v)
    return Path(os.environ.get("HOME") or Path.home()) / ".cache" / "jarvis-claps" / "uso_claude.json"


def ler_uso(caminho: Path) -> dict | None:
    """O JSON gravado pelo statusLine, ou None (sem arquivo, ilegível, não-objeto)."""
    try:
        with open(caminho, "rb") as f:
            dados = json.loads(f.read(64_000))
    except (OSError, ValueError, RecursionError):
        return None
    return dados if isinstance(dados, dict) else None


def _numero(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _janela(j) -> tuple[float, float] | None:
    if not isinstance(j, dict):
        return None
    p, r = j.get("used_percentage"), j.get("resets_at")
    if _numero(p) and 0 <= p <= 100 and _numero(r) and 0 < r < EPOCH_MAX:
        return float(p), float(r)
    return None


def _quando(resets_at: float, agora: datetime) -> str:
    """'hoje às catorze e meia' / 'amanhã à uma hora' / 'no sábado às nove horas', no fuso de
    `agora` (ingênuo = hora local do sistema). fromtimestamp com tz já respeita o horário de verão."""
    if agora.tzinfo is not None:
        quando = datetime.fromtimestamp(resets_at, tz=agora.tzinfo)
    else:
        quando = datetime.fromtimestamp(resets_at)
    dias = (quando.date() - agora.date()).days
    dia = agenda._quando(dias, quando.weekday())
    if dias >= 7:
        dia += " que vem"
    hora = agenda._com_preposicao("a", time(quando.hour, quando.minute))
    return f"{dia} {hora}"


def _idade(segundos: float) -> str:
    minutos = int(segundos // 60)
    if minutos < 120:
        return f"dado de há {minutos} minutos"
    return f"dado de há {minutos // 60} horas"


def frase_uso(dados, agora: datetime) -> str:
    """Frase falada com o uso de cada janela presente; SEM_USO se não houver nenhuma válida."""
    if not isinstance(dados, dict):
        return SEM_USO
    agora_ts = agora.timestamp()  # comparação em epoch (UTC): sem surpresa no horário de verão
    partes: list[str] = []
    usou_antes = False
    for nome in ("five_hour", "seven_day"):
        j = _janela(dados.get(nome))
        if j is None:
            continue
        pct, reset = j
        if reset <= agora_ts:
            partes.append(f"{SUJEITOS[nome]} já renovou")
            continue
        texto = f"{int(pct + 0.5)}% do {NOMES[nome]}, que renova {_quando(reset, agora)}"
        partes.append(texto if usou_antes else f"você usou {texto}")
        usou_antes = True
    if not partes:
        return SEM_USO
    frase = ", e ".join(partes)
    frase = frase[0].upper() + frase[1:]
    atualizado = dados.get("atualizado")
    if _numero(atualizado) and agora_ts - atualizado > VELHO_S:
        frase += "; " + _idade(agora_ts - atualizado)
    return frase + ", senhor."
