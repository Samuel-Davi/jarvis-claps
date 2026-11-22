"""Agenda determinística: perguntas sobre aulas respondidas pelo código, sem o LLM.

- carregar_agenda(): lê o agenda.toml ([[aula]] nome, dia, inicio, fim).
- intencao(): reconhece a pergunta por palavras-chave ("o que eu tenho hoje",
  "o que eu tenho amanhã", "qual minha próxima aula", "que horas é minha aula").
- responder(): monta a resposta a partir do dia e da hora atuais, com as horas por
  extenso (o Piper lê "14:00" mal).

Os dias e os números são escritos aqui, em português, sem depender do locale.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

from sessao import normalizar

DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira",
        "sábado", "domingo")
# Como o dia pode vir escrito no agenda.toml (sem acentos, depois de normalizar()).
_DIA_POR_NOME = {
    "segunda": 0, "segunda feira": 0, "terca": 1, "terca feira": 1, "quarta": 2,
    "quarta feira": 2, "quinta": 3, "quinta feira": 3, "sexta": 4, "sexta feira": 4,
    "sabado": 5, "domingo": 6,
}

_UNIDADES = ("zero", "um", "dois", "três", "quatro", "cinco", "seis", "sete", "oito", "nove",
             "dez", "onze", "doze", "treze", "catorze", "quinze", "dezesseis", "dezessete",
             "dezoito", "dezenove")
_DEZENAS = {2: "vinte", 3: "trinta", 4: "quarenta", 5: "cinquenta"}


@dataclass(frozen=True)
class Aula:
    nome: str
    dia: int  # 0 = segunda ... 6 = domingo
    inicio: time
    fim: time


# ---------------------------------------------------------------------------
# Leitura do agenda.toml
# ---------------------------------------------------------------------------

def _hora(valor: object, onde: str) -> time:
    try:
        h, m = str(valor).split(":")
        return time(int(h), int(m))
    except ValueError:
        raise ValueError(f"{onde}: hora inválida (use \"HH:MM\")") from None


def _dias(valor: object, onde: str) -> list[int]:
    """'segunda e quarta', 'terça, quinta' ou ["segunda", "quarta"] -> [0, 2]."""
    partes = valor if isinstance(valor, list) else [valor]
    # normalizar() já tira vírgulas e acentos; "segunda-feira" vira "segunda feira".
    nomes = [n for p in partes for n in normalizar(str(p)).split() if n not in ("e", "feira")]
    dias = [_DIA_POR_NOME.get(n) for n in nomes]
    if not dias or None in dias:
        raise ValueError(f"{onde}: dia inválido (use segunda, terça, ..., domingo; "
                         "vários: \"segunda e quarta\")")
    return sorted(set(dias))


def carregar_agenda(caminho: Path) -> list[Aula] | None:
    """Lista de aulas, ou None se o arquivo não existir. Erros dizem só a posição."""
    if not caminho.is_file():
        return None
    dados = tomllib.loads(caminho.read_text(encoding="utf-8"))
    aulas = []
    for i, a in enumerate(dados.get("aula", []), 1):
        onde = f"{caminho.name}, aula {i}"
        if not isinstance(a, dict) or not str(a.get("nome", "")).strip():
            raise ValueError(f"{onde}: falta o nome")
        dias = _dias(a.get("dia", ""), onde)
        inicio, fim = _hora(a.get("inicio"), onde), _hora(a.get("fim"), onde)
        if fim <= inicio:
            raise ValueError(f"{onde}: o fim precisa ser depois do início")
        aulas.extend(Aula(str(a["nome"]).strip(), d, inicio, fim) for d in dias)
    return sorted(aulas, key=lambda a: (a.dia, a.inicio))


# ---------------------------------------------------------------------------
# Intenção
# ---------------------------------------------------------------------------

_SOBRE_AGENDA = frozenset({"tenho", "agenda", "aula", "aulas", "compromisso", "compromissos"})


def intencao(texto: str) -> str | None:
    """'hoje', 'amanha', 'proxima', 'hora_aula' ou None (segue para o LLM)."""
    norm = normalizar(texto)
    palavras = set(norm.split())
    if "nao" in palavras or not palavras & _SOBRE_AGENDA:
        return None
    if "amanha" in palavras:
        return "amanha"
    if "proxima" in palavras and palavras & {"aula", "aulas"}:
        return "proxima"
    if ("que horas" in norm or "horario" in palavras) and palavras & {"aula", "aulas"}:
        return "hora_aula"
    if "hoje" in palavras or "o que eu tenho" in norm:
        return "hoje"
    return None


# ---------------------------------------------------------------------------
# Números e horas por extenso
# ---------------------------------------------------------------------------

def extenso(n: int, feminino: bool = False) -> str:
    """0 a 59: 21 -> 'vinte e um' ('vinte e uma' no feminino)."""
    if not 0 <= n <= 59:
        raise ValueError(f"fora de 0..59: {n}")
    dez, uni = divmod(n, 10)
    if n < 20:
        palavra = _UNIDADES[n]
    else:
        palavra = _DEZENAS[dez] + (f" e {_UNIDADES[uni]}" if uni else "")
    if feminino:
        palavra = palavra.replace("um", "uma").replace("dois", "duas")
    return palavra


def hora_extenso(t: time) -> str:
    """14:00 -> 'catorze horas'; 18:15 -> 'dezoito e quinze'; 13:30 -> 'treze e meia'."""
    if t.minute == 0 and t.hour == 0:
        return "meia-noite"
    if t.minute == 0 and t.hour == 12:
        return "meio-dia"
    h = extenso(t.hour, feminino=True)
    if t.minute == 0:
        return f"{h} hora" if t.hour == 1 else f"{h} horas"
    if t.minute == 30:
        return f"{h} e meia"
    return f"{h} e {extenso(t.minute)}"


def _com_preposicao(prep: str, t: time) -> str:
    """'a' -> 'às catorze horas' / 'ao meio-dia' / 'à uma hora'; 'de' -> 'das ...';
    'até' -> 'até as catorze horas'."""
    texto = hora_extenso(t)
    if texto == "meio-dia":
        artigo = "o"
    elif texto == "meia-noite" or t.hour == 1:
        artigo = "a"
    else:
        artigo = "as"
    if prep == "a":
        return {"o": "ao", "a": "à", "as": "às"}[artigo] + " " + texto
    if prep == "até":
        return f"até {artigo} {texto}"
    return {"o": "do", "a": "da", "as": "das"}[artigo] + " " + texto


def _quando(dias_a_frente: int, dia: int) -> str:
    if dias_a_frente == 0:
        return "hoje"
    if dias_a_frente == 1:
        return "amanhã"
    return ("no " if dia >= 5 else "na ") + DIAS[dia]


# ---------------------------------------------------------------------------
# Respostas
# ---------------------------------------------------------------------------

def _lista_do_dia(rotulo: str, dia: int, aulas: list[Aula]) -> str:
    do_dia = [a for a in aulas if a.dia == dia]
    if not do_dia:
        return f"{rotulo}, {DIAS[dia]}, o senhor não tem aulas."
    itens = [f"{a.nome}, {_com_preposicao('de', a.inicio)} {_com_preposicao('a', a.fim)}"
             for a in do_dia]
    lista = itens[0] if len(itens) == 1 else "; ".join(itens[:-1]) + "; e " + itens[-1]
    qtd = extenso(len(do_dia), feminino=True) if len(do_dia) < 60 else str(len(do_dia))
    return f"{rotulo}, {DIAS[dia]}, o senhor tem {qtd} {'aula' if len(do_dia) == 1 else 'aulas'}: {lista}."


def _atual_e_proxima(aulas: list[Aula], agora: datetime) -> tuple[Aula | None, tuple[int, Aula] | None]:
    """(aula em andamento, (dias à frente, próxima aula a começar)) a partir de `agora`."""
    hoje, hora = agora.weekday(), agora.time().replace(second=0, microsecond=0)
    atual = next((a for a in aulas if a.dia == hoje and a.inicio <= hora < a.fim), None)
    for k in range(8):  # hoje + 7 dias: na semana seguinte a mesma aula volta
        dia = (hoje + k) % 7
        for a in aulas:  # já ordenadas por dia e início
            if a.dia == dia and (k > 0 or a.inicio > hora):
                return atual, (k, a)
    return atual, None


def responder(intencao_: str, aulas: list[Aula], agora: datetime) -> str:
    """Frase pronta para falar. `agora` já no fuso da agenda."""
    if intencao_ == "hoje":
        return _lista_do_dia("Hoje", agora.weekday(), aulas)
    if intencao_ == "amanha":
        return _lista_do_dia("Amanhã", (agora + timedelta(days=1)).weekday(), aulas)
    if not aulas:
        return "Não há aulas na agenda, senhor."
    atual, prox = _atual_e_proxima(aulas, agora)
    partes = []
    if atual is not None:
        if intencao_ == "hora_aula":
            partes.append(f"A aula de {atual.nome} começou {_com_preposicao('a', atual.inicio)} "
                          f"e vai {_com_preposicao('até', atual.fim)}.")
        else:
            partes.append(f"O senhor está na aula de {atual.nome}, "
                          f"{_com_preposicao('até', atual.fim)}.")
    if prox is not None:
        k, a = prox
        if intencao_ == "hora_aula" and atual is None and k > 0:
            partes.append("Hoje não há mais aulas.")
        inicio = "A próxima é" if atual is not None or partes else "A próxima aula é"
        partes.append(f"{inicio} {a.nome}, {_quando(k, a.dia)} {_com_preposicao('a', a.inicio)}.")
    return " ".join(partes)
