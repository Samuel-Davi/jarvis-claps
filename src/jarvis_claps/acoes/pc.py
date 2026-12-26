"""Ações locais do PC por voz, sem LLM e sem shell: Não Perturbe, bloquear tela, fone Bluetooth.

`intencao(texto)` é pura e devolve o nome da ação ou None. `executar(acao, cfg_pc)` roda um
argv fixo (subprocess.run sem shell, timeout curto) e devolve a frase falada.

Ações: nao_perturbe_on, nao_perturbe_off, bloquear, fone_conectar, fone_desconectar.
"desligar" e "reiniciar" NÃO passam por `executar` (levanta ValueError): o claps.py pergunta
antes (`confirmacao_energia`, só "sim" ou o verbo da própria ação confirmam) e, confirmado,
chama `agendar_desligamento`, que espera `[pc] atraso_desligar` segundos num threading.Timer
e só então pede ao gnome-session (RequestShutdown|RequestReboot, via gdbus). `cancelar_desligamento()` desarma no prazo.
Com `[pc] simular_desligar` ausente ou true (padrão), só loga "simulado: poweroff".

Com JARVIS_SEM_MICROFONE=1 (testes/CI) a execução é sempre simulada, mesmo com simular=false.
Durante o atraso, `eh_cancelar_desligamento` cancela se houver qualquer palavra de parar.

cfg_pc: a tabela `[pc]` do config.toml; o carregador do claps.py mescla nela só o
`[pc.bluetooth] fone = "<MAC>"` do comandos.local.toml (fora do git), p.ex.
`{"ativo": True, "bluetooth": {"fone": "AA:BB:CC:DD:EE:FF"}}`. O MAC nunca vai para fala, log
nem erro.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading

from jarvis_claps.llm import memoria_fatos
from jarvis_claps.sessao.regras import normalizar

TIMEOUT_S = 3.0
TIMEOUT_BT_S = 10.0
_MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$", re.IGNORECASE)

_ARTIGOS = frozenset({"o", "a", "os", "as", "um", "uma", "meu", "minha"})
_NEGACOES = frozenset({"nao", "nunca", "nem"})
_PERGUNTAS = frozenset({"como", "qual", "quando", "onde", "porque", "quem", "quanto"})
_EXTRAS = (
    ("por", "favor"), ("pra", "mim"), ("para", "mim"),
    ("voce", "pode"), ("me", "diz"), ("me", "diga"), ("me", "fala"),
    ("jarvis",), ("pode",), ("agora",), ("ai",), ("tambem",),
    ("senhor",), ("ei",), ("ok",), ("ta",), ("beleza",), ("entao",), ("bom",), ("certo",),
)

_NP = "naoperturbe"  # "não perturbe" vira um token só (senão o "não" seria visto como negação)
_ALVOS_PC = ("notebook", "computador", "pc", "maquina")
_V_ON = ("ativa", "ative", "ativar", "ativo", "liga", "ligue", "ligar")
_V_OFF = ("desativa", "desative", "desativar", "desativo", "desliga", "desligue", "desligar")
_V_BLOQ = ("bloqueia", "bloqueie", "bloquear", "trava", "trave", "travar", "tranca", "trancar")
_V_CONECTAR = ("conecta", "conecte", "conectar", "liga", "ligue", "ligar")
_V_DESCONECTAR = ("desconecta", "desconecte", "desconectar", "desliga", "desligue", "desligar")
_V_DESLIGAR = ("desliga", "desligue", "desligar")
_V_REINICIAR = ("reinicia", "reinicie", "reiniciar")
_FONES = ("fone", "fone bluetooth", "fone de ouvido", "fones", "headset")


def _frases(verbos: tuple[str, ...], objetos: tuple[str, ...]) -> list[str]:
    return [f"{v} {o}" for v in verbos for o in objetos]


_FRASES_BRUTAS: dict[str, list[str]] = {
    "nao_perturbe_on": _frases(_V_ON, (_NP, f"modo {_NP}")) + [f"modo {_NP}", f"entra no modo {_NP}"],
    "nao_perturbe_off": _frases(_V_OFF, (_NP, f"modo {_NP}")) + [f"sai do modo {_NP}"],
    "bloquear": _frases(_V_BLOQ, ("tela", "computador", "pc", "notebook", "maquina")),
    "fone_conectar": _frases(_V_CONECTAR, _FONES),
    "fone_desconectar": _frases(_V_DESCONECTAR, _FONES),
    "desligar": _frases(_V_DESLIGAR, _ALVOS_PC),
    "reiniciar": _frases(_V_REINICIAR, _ALVOS_PC),
}


def normalizar_np(texto: str) -> str:
    """Texto normalizado com "não perturbe" (e as variações do STT) trocado por um token só."""
    n = normalizar(texto)
    # STT: "perturba" por "perturbe" e "ou" por "o" logo antes ("desativa ou não perturba").
    n = re.sub(r"\bou (?=nao perturb[ae]\b)", "o ", n)
    n = re.sub(r"\bnao perturb[ae]\b", _NP, n)
    # STT corta o "perturbe": "desativa o modo não" / "ativa o não" (só com "não" por último).
    return re.sub(rf"\b({'|'.join(_V_ON + _V_OFF)}) (?:o (?:modo )?|modo )nao$", rf"\1 {_NP}", n)


def _tokens(texto: str) -> tuple[str, ...]:
    return tuple(p for p in normalizar_np(texto).split() if p not in _ARTIGOS)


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


_FRASES: tuple[tuple[tuple[str, ...], str], ...] = tuple(
    sorted(
        {(_tokens(f), a) for a, lista in _FRASES_BRUTAS.items() for f in lista},
        key=lambda item: len(item[0]),
        reverse=True,
    )
)


def ativo(cfg: dict) -> bool:
    """[pc] ligado: só com `ativo = true` (bool) numa tabela. Única checagem (claps e
    ferramentas); qualquer outra forma (string, lista, ausente) é desligado."""
    cfg_pc = cfg.get("pc") if isinstance(cfg, dict) else None
    return isinstance(cfg_pc, dict) and cfg_pc.get("ativo") is True


def pede_energia(texto: str) -> bool:
    """A fala do senhor pede desligar/reiniciar o PC: verbo deslig*/reinici* e um alvo
    do PC ("notebook", "computador", "pc", "máquina"). Trava contra o LLM pedir energia
    sozinho (alucinação, ou texto injetado da agenda, do RAG ou da memória)."""
    palavras = normalizar(texto).split()
    verbo = any(p.startswith(("deslig", "reinici")) for p in palavras)
    return verbo and bool(set(palavras) & set(_ALVOS_PC))


def intencao(texto: str) -> str | None:
    """'nao_perturbe_on'|'nao_perturbe_off'|'bloquear'|'fone_conectar'|'fone_desconectar'|
    'desligar'|'reiniciar', ou None (inclui negações e perguntas)."""
    if "?" in texto:
        return None
    toks = _tokens(texto)
    if not toks or _NEGACOES & set(toks) or _PERGUNTAS & set(toks):
        return None
    for frase, acao in _FRASES:
        n = len(frase)
        for i in range(len(toks) - n + 1):
            if toks[i:i + n] == frase and _so_extras(toks[:i]) and _so_extras(toks[i + n:]):
                return acao
    return None


_COMANDOS: dict[str, tuple[str, tuple[str, ...]]] = {
    "nao_perturbe_on": ("gsettings", ("set", "org.gnome.desktop.notifications", "show-banners", "false")),
    "nao_perturbe_off": ("gsettings", ("set", "org.gnome.desktop.notifications", "show-banners", "true")),
    "bloquear": ("loginctl", ("lock-session",)),
}
_BT = {"fone_conectar": "connect", "fone_desconectar": "disconnect"}
_RESPOSTAS = {
    "nao_perturbe_on": "Modo não perturbe ativado, senhor.",
    "nao_perturbe_off": "Modo não perturbe desativado, senhor.",
    "bloquear": "Tela bloqueada, senhor.",
    "fone_conectar": "Fone conectado, senhor.",
    "fone_desconectar": "Fone desconectado, senhor.",
}
_FALHA_SEM_FONE = "Não tenho o fone configurado, senhor."


def _mac(cfg_pc: dict | None) -> str | None:
    bt = cfg_pc.get("bluetooth") if isinstance(cfg_pc, dict) else None
    fone = bt.get("fone") if isinstance(bt, dict) else None
    if isinstance(fone, str) and _MAC_RE.fullmatch(fone.strip()):
        return fone.strip().upper()
    return None


def executar(acao: str, cfg_pc: dict | None = None) -> str:
    """Executa a ação (sem shell, timeout curto) e devolve a fala; falhas viram frase amigável."""
    if acao in _BT:
        mac = _mac(cfg_pc)
        if mac is None:
            return _FALHA_SEM_FONE
        exe_nome, args, timeout = "bluetoothctl", (_BT[acao], mac), TIMEOUT_BT_S
    elif acao in _COMANDOS:
        exe_nome, args = _COMANDOS[acao]
        timeout = TIMEOUT_S
    else:
        raise ValueError(f"ação de PC não executável: {acao!r}")
    exe = shutil.which(exe_nome)
    if exe is None:
        return f"Não encontrei o {exe_nome} instalado, senhor."
    try:
        r = subprocess.run(
            [exe, *args], capture_output=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return "Isso demorou demais e desisti, senhor."
    except OSError:
        return "Não consegui fazer isso agora, senhor."
    saida = f"{r.stdout or ''} {r.stderr or ''}".lower()
    if r.returncode != 0 or "failed" in saida or "not available" in saida:
        return "Não consegui fazer isso agora, senhor."
    return _RESPOSTAS[acao]


# ---------------------------------------------------------------------------
# Desligar / reiniciar: confirmação, atraso cancelável e modo simulado
# ---------------------------------------------------------------------------

ATRASO_PADRAO_S = 10.0
_ATRASO_MAX_S = 300.0
TIMEOUT_ENERGIA_S = 15.0
_ENERGIA = {"desligar": "poweroff", "reiniciar": "reboot"}
# Pelo gnome-session, não pelo systemctl: o gnome-session segura um inibidor "block" de
# shutdown e o systemctl sem terminal (o serviço) recusa e sai com 1. RequestShutdown e
# RequestReboot não abrem diálogo; o GNOME fecha os apps direito (e respeita quem inibe).
_METODO_GNOME = {"poweroff": "org.gnome.SessionManager.RequestShutdown",
                 "reboot": "org.gnome.SessionManager.RequestReboot"}
_GERUNDIO = {"desligar": "Desligando", "reiniciar": "Reiniciando"}
VERBOS_CONFIRMAR = {
    "desligar": frozenset({"desliga", "desligar", "desligue"}),
    "reiniciar": frozenset({"reinicia", "reiniciar", "reinicie"}),
}
PERGUNTAS_ENERGIA = {
    "desligar": "Quer mesmo desligar o notebook, senhor?",
    "reiniciar": "Quer mesmo reiniciar o notebook, senhor?",
}
CANCELADO_ENERGIA = {
    "desligar": "Cancelado, não vou desligar, senhor.",
    "reiniciar": "Cancelado, não vou reiniciar, senhor.",
}
CONTINUA_ENERGIA = {  # aviso de fim de sessão com o prazo ainda correndo
    "desligar": "O desligamento continua, senhor.",
    "reiniciar": "O reinício continua, senhor.",
}

# Durante o atraso, na dúvida cancela: QUALQUER uma destas palavras em qualquer posição.
_CANCELAR_PALAVRAS = frozenset({"cancela", "cancelar", "cancele", "para", "pare", "parar",
                                "espera", "espere", "pera", "perai", "nao", "chega", "esquece"})
_CANCELAR_EXPRESSOES = ("mudei de ideia", "melhor nao")
# Dúvida ou espanto ("O quê?", "Hã?", "Como?") durante o prazo também cancela.
_DUVIDA_PALAVRAS = frozenset({"que", "como", "hein", "ha", "oi"})

_criar_timer = threading.Timer  # trocado nos testes por um timer falso
_ambiente = os.environ  # trava de defesa; os testes injetam {} para provar o argv
_trava = threading.Lock()
_pendente: dict | None = None  # {"acao", "timer", "id", "simulado"}


# Na confirmação de energia, além de "sim" e dos verbos da própria ação, só estas palavras
# podem aparecer; qualquer outra (um alvo como "música", "de lavar", "e", "isso", "depois")
# faz o True virar None: na dúvida não desliga (custa pedir de novo).
_CORTESIA_CONFIRMAR = frozenset({"sim", "pode", "ok", "jarvis", "senhor", "por", "favor",
                                 "com", "certeza", "claro"})
_PERMITIDAS_CONFIRMAR = _CORTESIA_CONFIRMAR | _ARTIGOS | frozenset(_ALVOS_PC)


def confirmacao_energia(texto: str, acao: str) -> bool | None:
    """True só com "sim" ou o verbo da PRÓPRIA ação ("desliga" não confirma reiniciar) e
    nenhuma palavra fora de _PERMITIDAS_CONFIRMAR ("sim, desliga a música" -> None);
    False com negação; None (= não executa) para neutros ("ok", "pode"), ruído e outro assunto."""
    verbos = VERBOS_CONFIRMAR[acao]
    decisao = memoria_fatos.resposta_confirmacao(texto, verbos=verbos)
    if decisao is True:
        palavras = set(normalizar(texto).split())
        if "sim" not in palavras and not palavras & verbos:
            return None
        if palavras - _PERMITIDAS_CONFIRMAR - verbos:
            return None
    return decisao


def eh_cancelar_desligamento(texto: str) -> bool:
    """'cancela', 'pode parar', 'desliga não', 'mudei de ideia'... (só com algo armado).
    Generoso de propósito: cancelar à toa custa pedir de novo; não cancelar desliga o PC."""
    n = normalizar(texto)
    if texto.rstrip().endswith("?") or _DUVIDA_PALAVRAS & set(n.split()):
        return True
    return bool(_CANCELAR_PALAVRAS & set(n.split())) or any(
        f" {e} " in f" {n} " for e in _CANCELAR_EXPRESSOES)


def _atraso(cfg_pc: dict | None) -> float:
    v = cfg_pc.get("atraso_desligar", ATRASO_PADRAO_S) if isinstance(cfg_pc, dict) else None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= _ATRASO_MAX_S:
        return ATRASO_PADRAO_S
    return float(v)


def simular(cfg_pc: dict | None) -> bool:
    """Só `simular_desligar = false` (bool) desliga de verdade; ausente ou inválido simula."""
    return not (isinstance(cfg_pc, dict) and cfg_pc.get("simular_desligar", True) is False)


def aviso_desligamento(acao: str, cfg_pc: dict | None) -> str:
    return f"{_GERUNDIO[acao]} em {_atraso(cfg_pc):g} segundos, diga cancelar, senhor."


def desligamento_pendente() -> str | None:
    with _trava:
        return _pendente["acao"] if _pendente is not None else None


def agendar_desligamento(acao: str, cfg_pc: dict | None) -> None:
    """Arma o timer; um agendamento anterior ainda pendente é desarmado."""
    global _pendente
    if acao not in _ENERGIA:
        raise ValueError(f"ação de energia desconhecida: {acao!r}")
    segundos, simulado = _atraso(cfg_pc), simular(cfg_pc)
    ident = object()
    timer = _criar_timer(segundos, _disparar, args=(ident,))
    timer.daemon = True  # serviço parado no meio do prazo = não desliga
    with _trava:
        if _pendente is not None:
            _pendente["timer"].cancel()
        _pendente = {"acao": acao, "timer": timer, "id": ident, "simulado": simulado}
        timer.start()
    print(f"  pc: {_ENERGIA[acao]} em {segundos:g}s{' (simulado)' if simulado else ''}")


def cancelar_desligamento() -> bool:
    """True se havia desligar/reiniciar pendente e ele foi desarmado a tempo."""
    global _pendente
    with _trava:
        if _pendente is None:
            return False
        _pendente["timer"].cancel()
        _pendente = None
    print("  pc: desligamento cancelado")
    return True


def _disparar(ident: object) -> None:
    global _pendente
    with _trava:  # cancelado (ou substituído) antes daqui: o id não bate e nada roda
        if _pendente is None or _pendente["id"] is not ident:
            return
        acao, simulado = _pendente["acao"], _pendente["simulado"]
        _pendente = None
    _executar_energia(acao, simulado)


def _travado() -> bool:
    """JARVIS_SEM_MICROFONE=1 (testes/CI): nunca desliga de verdade, nem com simular=false."""
    return _ambiente.get("JARVIS_SEM_MICROFONE") == "1"


def _executar_energia(acao: str, simulado: bool) -> bool:
    verbo = _ENERGIA[acao]
    if simulado or _travado():
        print(f"  pc: simulado: {verbo}{'' if simulado else ' (JARVIS_SEM_MICROFONE=1)'}")
        return True
    exe = shutil.which("gdbus")
    if exe is None:
        print("  ⚠ pc: gdbus não encontrado")
        return False
    print(f"  pc: gnome-session {verbo}")
    argv = [exe, "call", "--session", "--dest", "org.gnome.SessionManager",
            "--object-path", "/org/gnome/SessionManager", "--method", _METODO_GNOME[verbo]]
    try:
        r = subprocess.run(argv, capture_output=True, encoding="utf-8",
                           errors="replace", timeout=TIMEOUT_ENERGIA_S, check=False)
    except (subprocess.TimeoutExpired, OSError) as e:
        print(f"  ⚠ pc: {verbo} falhou ({type(e).__name__})")
        return False
    if r.returncode != 0:
        print(f"  ⚠ pc: {verbo} saiu com {r.returncode}")
        return False
    return True
