"""Controle local de mídia via playerctl (MPRIS), sem LLM e sem shell.

Reconhece frases fixas para pausar, continuar, avançar, voltar e consultar o que está
tocando em qualquer player compatível (Chrome/YouTube, Spotify, VLC).
"Para" e "espera" sozinhos continuam com sessao.eh_parar (calar o Jarvis), e
"pode parar" continua com sessao.eh_encerramento.
"""

from __future__ import annotations

import shutil
import subprocess

from sessao import normalizar

TIMEOUT_S = 2.0

_ARTIGOS = frozenset({"o", "a", "os", "as", "um", "uma"})
_NEGACOES = frozenset({"nao", "nunca", "nem"})
_EXTRAS = (
    ("por", "favor"), ("pra", "mim"), ("para", "mim"),
    ("voce", "pode"), ("me", "diz"), ("me", "diga"), ("me", "fala"),
    ("jarvis",), ("pode",), ("agora",), ("ai",), ("tambem",),
    ("senhor",), ("ei",), ("ok",), ("ta",), ("beleza",), ("entao",), ("bom",), ("certo",),
)

_FRASES_BRUTAS: dict[str, tuple[str, ...]] = {
    "pausar": (
        "pausa", "pause", "pausar",
        "pausa a musica", "pause a musica", "pausar a musica",
        "pausa o video", "pause o video", "pausar o video",
        "pausa o som", "pause o som", "pausar o som",
        "pausa a midia", "pause a midia", "pausar a midia",
        "pausa o player", "pause o player", "pausar o player",
        "pausa o audio", "pause o audio", "pausar o audio",
        "da pausa", "dar pausa", "coloca em pausa", "bota em pausa",
        "para a musica", "pare a musica", "parar a musica",
        "para o video", "pare o video", "parar o video",
        "para de tocar", "pare de tocar", "parar de tocar",
    ),
    "continuar": (
        "continua a musica", "continue a musica", "continuar a musica",
        "continua o video", "continue o video", "continuar o video",
        "continua tocando", "continue tocando", "continuar tocando",
        "despausa", "despause", "despausar",
        "despausa a musica", "despause a musica", "despausar a musica",
        "despausa o video", "despause o video", "despausar o video",
        "tira da pausa", "tirar da pausa", "tira de pausa", "tirar de pausa",
        "volta a tocar", "volte a tocar", "voltar a tocar",
        "da play", "dar play", "da o play", "dar o play", "play",
        "solta o som", "solta a musica", "toca a musica", "toca",
    ),
    "proxima": (
        "proxima", "proxima musica", "proxima faixa", "proximo video",
        "passa a musica", "passar a musica", "passa essa", "passa de musica",
        "pula essa", "pule essa", "pular essa",
        "pula a musica", "pule a musica", "pular a musica",
        "pula essa musica", "pule essa musica", "pular essa musica",
        "pula de musica", "pular de musica",
        "pula o video", "pule o video", "pular o video",
        "muda a musica", "muda de musica", "troca a musica", "troca de musica",
        "avanca a musica", "avancar a musica",
    ),
    "anterior": (
        "musica anterior", "faixa anterior", "video anterior", "anterior",
        "volta a musica", "volte a musica", "voltar a musica",
        "volta a musica anterior", "volte a musica anterior", "voltar a musica anterior",
        "volta uma musica", "volte uma musica", "voltar uma musica",
        "volta o video", "volte o video", "voltar o video",
        "volta para a musica anterior", "volta pra musica anterior",
    ),
    "tocando": (
        "o que esta tocando", "o que ta tocando", "que esta tocando", "que ta tocando",
        "que musica e essa", "qual musica e essa", "qual e essa musica",
        "qual e a musica", "qual a musica",
        "qual musica esta tocando", "qual musica ta tocando",
        "que musica esta tocando", "que musica ta tocando",
        "nome da musica", "qual o nome da musica", "qual e o nome da musica",
    ),
}


def _tokens(texto: str) -> tuple[str, ...]:
    return tuple(p for p in normalizar(texto).split() if p not in _ARTIGOS)


def _so_extras(toks: tuple[str, ...]) -> bool:
    i = 0
    while i < len(toks):
        for extra in _EXTRAS:
            if toks[i:i + len(extra)] == extra:
                i += len(extra)
                break
        else:
            return False
    return True


def _posicoes(toks: tuple[str, ...], frase: tuple[str, ...]) -> list[int]:
    n = len(frase)
    return [i for i in range(len(toks) - n + 1) if toks[i:i + n] == frase]


_FRASES: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    sorted(
        {(_tokens(f), acao) for acao, lista in _FRASES_BRUTAS.items() for f in lista},
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def intencao(texto: str) -> str | None:
    """Retorna 'pausar'|'continuar'|'proxima'|'anterior'|'tocando', ou None."""
    toks = _tokens(texto)
    if not toks or _NEGACOES & set(toks):
        return None
    for frase, acao in _FRASES:
        for i in _posicoes(toks, frase):
            if _so_extras(toks[:i]) and _so_extras(toks[i + len(frase):]):
                return acao
    return None


_COMANDOS: dict[str, tuple[str, ...]] = {
    "pausar": ("-a", "pause"),
    "continuar": ("play",),
    "proxima": ("next",),
    "anterior": ("previous",),
    "tocando": ("-a", "metadata", "--format", "{{status}}\t{{artist}} — {{title}}"),
}

_RESPOSTAS: dict[str, str] = {
    "pausar": "Pausado, senhor.",
    "continuar": "Continuando, senhor.",
    "proxima": "Próxima, senhor.",
    "anterior": "Voltando para a anterior, senhor.",
}


def _rodar(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=TIMEOUT_S,
        check=False,
    )


def _escolher_player(exe: str) -> tuple[str | None, str | None]:
    """Com vários players, prefere o que está Playing (senão Paused).

    Retorna (player_instance | None, mensagem_erro | None).
    """
    r = _rodar([exe, "-a", "status", "--format", "{{playerInstance}}\t{{status}}"])
    if r.returncode != 0:
        erro = f"{r.stderr or ''} {r.stdout or ''}".lower()
        if "no players found" in erro:
            return None, "Nenhum player aberto, senhor."
        return None, None
    pausado: str | None = None
    for linha in (r.stdout or "").splitlines():
        inst, sep, status = linha.partition("\t")
        inst, status = inst.strip(), status.strip().lower()
        if not sep or not inst:
            continue
        if status == "playing":
            return inst, None
        if status == "paused" and pausado is None:
            pausado = inst
    return pausado, None


def _formatar_tocando(saida: str) -> str:
    """Escolhe o player em reprodução (Playing) entre as linhas e formata a fala."""
    candidatos: list[tuple[int, str]] = []
    for linha in saida.splitlines():
        if "\t" in linha:
            status, _, meta = linha.partition("\t")
            prioridade = 0 if status.strip().lower() == "playing" else 1
        else:
            meta = linha
            prioridade = 1
        bruto = meta.strip("\r\n")
        artista, sep, titulo = bruto.partition(" — ")
        artista, titulo = artista.strip(), titulo.strip()
        if sep:
            if artista and titulo:
                candidatos.append((prioridade, f"Está tocando {titulo}, de {artista}, senhor."))
            elif titulo:
                candidatos.append((prioridade, f"Está tocando {titulo}, senhor."))
            elif artista:
                candidatos.append((prioridade, f"Está tocando {artista}, senhor."))
        elif bruto.strip():
            candidatos.append((prioridade, f"Está tocando {bruto.strip()}, senhor."))
    if not candidatos:
        return "Não consegui identificar o que está tocando, senhor."
    candidatos.sort(key=lambda item: item[0])
    return candidatos[0][1]


def executar(acao: str) -> str:
    """Executa a ação de mídia via playerctl (sem shell, timeout 2 s) e devolve a fala."""
    if acao not in _COMANDOS:
        raise ValueError(f"ação de mídia desconhecida: {acao!r}")
    exe = shutil.which("playerctl")
    if exe is None:
        return "Não encontrei o playerctl instalado, senhor."
    try:
        argv = [exe, *_COMANDOS[acao]]
        if acao in ("continuar", "proxima", "anterior"):
            alvo, erro_alvo = _escolher_player(exe)
            if erro_alvo is not None:
                return erro_alvo
            if alvo:
                argv = [exe, "-p", alvo, *_COMANDOS[acao]]
        r = _rodar(argv)
    except FileNotFoundError:
        return "Não encontrei o playerctl instalado, senhor."
    except subprocess.TimeoutExpired:
        return "O player não respondeu a tempo, senhor."
    except OSError:
        return "Não consegui controlar a mídia agora, senhor."

    if r.returncode != 0:
        erro = f"{r.stderr or ''} {r.stdout or ''}".lower()
        if "no player could handle" in erro:
            return "O player não aceitou esse comando, senhor."
        if "no players found" in erro or "no player" in erro:
            return "Nenhum player aberto, senhor."
        if acao == "tocando" and "no metadata" in erro:
            return "Não consegui identificar o que está tocando, senhor."
        return "Não consegui controlar a mídia agora, senhor."

    if acao != "tocando":
        return _RESPOSTAS[acao]

    return _formatar_tocando(r.stdout or "")
