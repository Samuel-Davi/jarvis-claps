"""Briefing do dia ("Bom dia, Jarvis"): junta rotina, tempo e lembretes de hoje numa fala.

Funções puras: quem consulta Routinely, Open-Meteo e o banco de lembretes é a sessão (sessao_voz.py).
Cada parte é opcional; uma fonte fora do ar some da fala em vez de travar o briefing.
"""

from __future__ import annotations

import re
from datetime import datetime

from jarvis_claps.sessao.regras import normalizar

# "Bom dia, Jarvis" sozinho (sem outro pedido na mesma fala) ou pedido explícito do resumo.
_SAUDACAO = re.compile(r"^(?:(?:ei|oi|ola|e ai)\s+)?(?:jarvis\s+)?bom dia(?:\s+jarvis)?(?:\s+senhor)?$")
_PEDIDO = re.compile(
    r"\b(?:briefing|resumo do (?:meu )?dia|resumo de hoje|"
    r"como (?:esta|ta|vai ser|e que esta|e que ta) (?:o )?meu dia)\b"
)


def intencao(texto: str) -> bool:
    """True para "bom dia, Jarvis" (só a saudação) ou pedido explícito do resumo do dia."""
    norm = normalizar(texto)
    if not norm or re.search(r"\bnao\b", norm):
        return False
    return bool(_SAUDACAO.match(norm) or _PEDIDO.search(norm))


def lembretes_hoje(quandos_textos: list[tuple[float, str]], agora: datetime) -> str | None:
    """'Hoje você tem 2 lembretes; o próximo às 15h, tomar remédio.' ou None se não houver.

    Recebe (quando_epoch, texto) dos lembretes pendentes; conta só os de hoje que ainda
    não passaram.
    """
    hoje = []
    for quando, texto in quandos_textos:
        dt = datetime.fromtimestamp(quando, tz=agora.tzinfo)
        if dt.date() == agora.date() and quando >= agora.timestamp():
            hoje.append((dt, texto))
    if not hoje:
        return None
    hoje.sort(key=lambda item: item[0])
    dt, texto = hoje[0]
    hora = f"{dt.hour}h" if dt.minute == 0 else f"{dt.hour}h{dt.minute:02d}"
    if len(hoje) == 1:
        return f"Hoje você tem 1 lembrete, às {hora}: {texto}."
    return f"Hoje você tem {len(hoje)} lembretes; o próximo às {hora}: {texto}."


def montar(partes: list[str | None]) -> str:
    """Junta as frases que existirem; sem nenhuma, avisa que não há nada."""
    frases = [p.strip() for p in partes if p and p.strip()]
    if not frases:
        return "Não consegui montar o resumo do dia agora, senhor."
    return " ".join(frases)
