"""Ferramentas que o LLM pode pedir ([ferramentas]), sempre executadas aqui, pelo código.

O modelo só escolhe: o nome da ferramenta e os argumentos vêm na resposta
(`tool_calls`, formato OpenAI) e passam por uma lista fechada. Nada que o modelo
gera vira comando de shell: abrir_programa só aceita os nomes de [comandos.*],
pesquisar_na_internet usa a URL fixa de [pesquisa] (consulta codificada),
estado_do_pc só lê /proc, /sys e o nvidia-smi, e volume só chama o wpctl com
valores limitados. Com "não"/"nunca"/"nem" na fala, nenhuma ação roda.
Testável sem microfone e sem LLM.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import acoes
from sessao import Comando, carregar_comandos, executar_comando, normalizar

MAX_CHAMADAS = 3  # tool_calls executadas por resposta
NOMES = ("abrir_programa", "pesquisar_na_internet", "estado_do_pc", "volume")
_NEGACOES = frozenset({"nao", "nunca", "nem"})
_ITENS_PC = ("bateria", "memoria", "processador", "disco", "gpu", "tudo")
_ACOES_VOLUME = ("aumentar", "diminuir", "mudo", "tirar_mudo", "definir")
PASSO_VOLUME = 10  # % por "aumenta"/"diminui"


def ativas(cfg: dict) -> bool:
    return bool(cfg.get("ferramentas", {}).get("ativo", False))


def _nome_do_comando(c: dict, chave: str) -> str:
    """"Abrindo o VS Code, senhor." -> "o VS Code"; sem "Abrindo", a chave."""
    m = re.match(r"\s*abrindo\s+(.+?)(?:\s*,\s*senhor)?[.!]*\s*$", str(c.get("resposta", "")),
                 re.IGNORECASE)
    return m.group(1) if m else chave


def definicoes(cfg: dict) -> list[dict]:
    """As ferramentas no formato OpenAI (`tools` do /v1/chat/completions)."""
    progs = {k: _nome_do_comando(v, k) for k, v in cfg.get("comandos", {}).items()
             if isinstance(v, dict)}
    tools = []
    if progs:
        tools.append({"type": "function", "function": {
            "name": "abrir_programa",
            "description": ("Abre um programa ou site do senhor. Opções: "
                            + "; ".join(f"{k} = {v}" for k, v in progs.items())
                            + ". Só use quando o senhor pedir para abrir."),
            "parameters": {"type": "object", "properties": {
                "programa": {"type": "string", "enum": list(progs)}},
                "required": ["programa"]}}})
    if cfg.get("pesquisa", {}).get("ativo", False):
        tools.append({"type": "function", "function": {
            "name": "pesquisar_na_internet",
            "description": ("Abre uma busca no Google. Use quando o senhor pedir para pesquisar, "
                            "ou para fatos atuais (notícias, resultados, preços)."),
            "parameters": {"type": "object", "properties": {
                "consulta": {"type": "string", "description": "o que pesquisar, curto"}},
                "required": ["consulta"]}}})
    tools.append({"type": "function", "function": {
        "name": "estado_do_pc",
        "description": "Diz bateria, memória RAM, processador, disco ou GPU do computador.",
        "parameters": {"type": "object", "properties": {
            "item": {"type": "string", "enum": list(_ITENS_PC)}}, "required": ["item"]}}})
    tools.append({"type": "function", "function": {
        "name": "volume",
        "description": "Muda o volume do som do computador.",
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": list(_ACOES_VOLUME)},
            "nivel": {"type": "integer", "description": "0 a 100, só com definir"}},
            "required": ["acao"]}}})
    return tools


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------

def _argumentos(chamada: dict) -> dict:
    bruto = (chamada.get("function") or {}).get("arguments") or "{}"
    if isinstance(bruto, dict):
        return bruto
    try:
        args = json.loads(bruto)
    except (TypeError, ValueError):
        raise ValueError("argumentos em JSON inválido") from None
    if not isinstance(args, dict):
        raise ValueError("argumentos não são um objeto")
    return args


def executar(cfg: dict, chamadas: list[dict], fala: str,
             executar_cmd: Callable[[Comando], None] = executar_comando) -> list[tuple[str, str]]:
    """Executa até MAX_CHAMADAS `tool_calls` e devolve [(nome, resposta falada)].
    `executar_cmd` roda os Comando (argv fixo, sem shell); o claps passa o dele.

    Nome fora da lista ou argumento inválido vira uma resposta de erro, sem executar.
    Com negação na fala do senhor, nada que muda o PC roda.
    """
    negado = bool(_NEGACOES & set(normalizar(fala).split()))
    feitas: list[tuple[str, str]] = []
    for chamada in chamadas[:MAX_CHAMADAS]:
        nome = str((chamada.get("function") or {}).get("name", ""))
        if nome not in NOMES:
            feitas.append(("desconhecida", "Não sei fazer isso ainda, senhor."))
            continue
        if negado and nome != "estado_do_pc":
            feitas.append((nome, "Certo, senhor."))
            continue
        try:
            args = _argumentos(chamada)
            feitas.append((nome, _FUNCOES[nome](cfg, args, executar_cmd)))
        except ValueError as e:
            print(f"  ⚠ ferramenta {nome}: {e}")  # o erro, nunca os argumentos
            feitas.append((nome, "Não entendi o pedido, senhor."))
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            print(f"  ⚠ ferramenta {nome} falhou: {str(e)[:120]}")
            feitas.append((nome, "Não consegui fazer isso, senhor."))
    return feitas


def _abrir_programa(cfg: dict, args: dict, executar_cmd: Callable[[Comando], None]) -> str:
    chave = args.get("programa")
    c = cfg.get("comandos", {}).get(chave) if isinstance(chave, str) else None
    if not isinstance(c, dict):
        raise ValueError("programa fora da lista")
    cmd = next(v for v in carregar_comandos({"comandos": {chave: c}}).values())
    executar_cmd(cmd)
    return cmd.resposta


def _pesquisar(cfg: dict, args: dict, executar_cmd: Callable[[Comando], None]) -> str:
    consulta = args.get("consulta")
    if not isinstance(consulta, str) or not consulta.strip():
        raise ValueError("consulta vazia")
    cmd = acoes.comando_pesquisa(cfg, consulta.strip()[:acoes.MAX_CONSULTA])
    executar_cmd(cmd)
    return cmd.resposta


# --- estado do PC: só leitura de /proc, /sys e nvidia-smi --------------------------------

def _bateria() -> str:
    for b in sorted(Path("/sys/class/power_supply").glob("BAT*")):
        try:
            cap = int((b / "capacity").read_text().strip())
            status = (b / "status").read_text().strip()
        except (OSError, ValueError):
            continue
        estado = {"Charging": ", carregando", "Full": ", carregada",
                  "Discharging": ", na bateria"}.get(status, "")
        return f"a bateria está em {cap} por cento{estado}"
    return "não encontrei a bateria"


def _memoria() -> str:
    info = {}
    for linha in Path("/proc/meminfo").read_text().splitlines():
        chave, _, valor = linha.partition(":")
        info[chave] = int(valor.split()[0])  # kB
    total, livre = info["MemTotal"], info["MemAvailable"]
    usada = 100 * (total - livre) / total
    return f"a memória está {usada:.0f} por cento usada, {livre / 1048576:.1f} gigas livres"


def _processador(intervalo: float = 0.25) -> str:
    def amostra() -> tuple[int, int]:
        campos = [int(x) for x in Path("/proc/stat").read_text().split("\n", 1)[0].split()[1:]]
        ocioso = campos[3] + (campos[4] if len(campos) > 4 else 0)
        return sum(campos), ocioso
    t1, o1 = amostra()
    time.sleep(intervalo)
    t2, o2 = amostra()
    uso = 100 * (1 - (o2 - o1) / max(1, t2 - t1))
    return f"o processador está em {uso:.0f} por cento"


def _disco() -> str:
    partes = []
    for nome, caminho in (("o disco", "/"),):
        u = shutil.disk_usage(caminho)
        partes.append(f"{nome} está {100 * u.used / u.total:.0f} por cento usado, "
                      f"{u.free / 1e9:.0f} gigas livres")
    return "; ".join(partes)


def _gpu() -> str:
    exe = shutil.which("nvidia-smi")
    if exe is None:
        return "não encontrei a placa de vídeo"
    r = subprocess.run([exe, "--query-gpu=temperature.gpu,utilization.gpu,memory.used,memory.total",
                        "--format=csv,noheader,nounits"], capture_output=True, text=True,
                       timeout=5, check=True)
    temp, uso, usada, total = (int(float(x)) for x in r.stdout.splitlines()[0].split(","))
    return (f"a placa de vídeo está a {temp} graus, {uso} por cento de uso e "
            f"{100 * usada / total:.0f} por cento da memória")


_LEITORES = {"bateria": _bateria, "memoria": _memoria, "processador": _processador,
             "disco": _disco, "gpu": _gpu}


def _estado_do_pc(_cfg: dict, args: dict, _executar_cmd=None) -> str:
    item = args.get("item", "tudo")
    if item not in _ITENS_PC:
        raise ValueError("item fora da lista")
    itens = list(_LEITORES) if item == "tudo" else [item]
    partes = []
    for i in itens:
        try:
            partes.append(_LEITORES[i]())
        except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError):
            partes.append(f"não consegui ler {'a memória' if i == 'memoria' else 'o ' + i}")
    texto = "; ".join(partes)
    return texto[0].upper() + texto[1:] + ", senhor."


# --- volume: só o wpctl, valores limitados ----------------------------------------------

ALVO_SOM = "@DEFAULT_AUDIO_SINK@"


def _wpctl(*args: str) -> str:
    exe = shutil.which("wpctl")
    if exe is None:
        raise RuntimeError("wpctl não encontrado")
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=5,
                          check=True).stdout


def volume_atual() -> int:
    m = re.search(r"Volume:\s*([\d.]+)", _wpctl("get-volume", ALVO_SOM))
    if not m:
        raise RuntimeError("volume ilegível")
    return round(float(m.group(1)) * 100)


def _volume(_cfg: dict, args: dict, _executar_cmd=None) -> str:
    acao = args.get("acao")
    if acao not in _ACOES_VOLUME:
        raise ValueError("ação de volume fora da lista")
    if acao == "mudo":
        _wpctl("set-mute", ALVO_SOM, "1")
        return "Som desligado, senhor."
    if acao == "tirar_mudo":
        _wpctl("set-mute", ALVO_SOM, "0")
        return "Som ligado, senhor."
    if acao == "definir":
        nivel = args.get("nivel")
        if isinstance(nivel, bool) or not isinstance(nivel, (int, float)):
            raise ValueError("nível ausente")
        alvo = int(nivel)
    else:
        alvo = volume_atual() + (PASSO_VOLUME if acao == "aumentar" else -PASSO_VOLUME)
    alvo = max(0, min(100, alvo))
    _wpctl("set-mute", ALVO_SOM, "0")
    _wpctl("set-volume", ALVO_SOM, f"{alvo / 100:.2f}")
    return f"Volume em {alvo} por cento, senhor."


_FUNCOES = {"abrir_programa": _abrir_programa, "pesquisar_na_internet": _pesquisar,
            "estado_do_pc": _estado_do_pc, "volume": _volume}
