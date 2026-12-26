"""Ferramentas que o LLM pode pedir ([ferramentas]), sempre executadas aqui, pelo código.

O modelo só escolhe: o nome da ferramenta e os argumentos vêm na resposta
(`tool_calls`, formato OpenAI) e passam por uma lista fechada. Nada que o modelo
gera vira comando de shell: abrir_programa só aceita os nomes de [comandos.*],
pesquisar_na_internet usa a URL fixa de [pesquisa] (consulta codificada),
estado_do_pc só lê /proc, /sys e o nvidia-smi, e volume só chama o wpctl com
valores limitados. Com "não"/"nunca"/"nem" na fala, nenhuma ação roda.
Lembretes (criar_lembrete, listar_lembretes, cancelar_lembrete) só existem com o
repositório de lembretes do claps (`repo_lembretes`); o atalho de voz continua com prioridade.
energia (desligar/reiniciar) NUNCA executa aqui: só devolve a pergunta do claps
(`pedir_confirmacao`); o desligamento real fica no claps, depois do "sim".
Testável sem microfone e sem LLM.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from jarvis_claps.acoes import acoes
from jarvis_claps.acoes import lembretes
from jarvis_claps.acoes import midia
from jarvis_claps.acoes import pc
from jarvis_claps.sessao.regras import Comando, agora_no_fuso, carregar_comandos, executar_comando

MAX_CHAMADAS = 3  # tool_calls executadas por resposta
NOMES = ("abrir_programa", "pesquisar_na_internet", "estado_do_pc", "volume",
         "nao_perturbe", "bloquear_tela", "fone_bluetooth", "midia", "energia",
         "criar_lembrete", "listar_lembretes", "cancelar_lembrete")
NOMES_LEMBRETE = ("criar_lembrete", "listar_lembretes", "cancelar_lembrete")  # exigem repositório
MAX_TEXTO_LEMBRETE = 120
MAX_DIAS_LEMBRETE = 366
MAX_MINUTOS_LEMBRETE = 10080  # 7 dias
_ISO_LOCAL = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}")
_NOMES_PC = frozenset({"nao_perturbe", "bloquear_tela", "fone_bluetooth",
                       "energia"})  # exigem [pc] ativo
_ACOES_ENERGIA = ("desligar", "reiniciar")
NAO_CONSIGO = "Não consigo fazer isso por aqui, senhor."
# energia junto com outra chamada na mesma resposta: não pergunta (um "sim" depois
# serviria a pedidos misturados); o senhor pede de novo, sozinho. Mesmo texto do claps.
ENERGIA_SOZINHA = "Desligar ou reiniciar só num pedido sozinho, senhor. Peça de novo."
_ACOES_MIDIA = ("pausar", "continuar", "proxima", "anterior", "tocando")
_NEGACOES = frozenset({"nao", "nunca", "nem"})
_ITENS_PC = ("bateria", "memoria", "processador", "disco", "gpu", "tudo")
_ACOES_VOLUME = ("aumentar", "diminuir", "mudo", "tirar_mudo", "definir", "consultar")
PASSO_VOLUME = 10  # % por "aumenta"/"diminui"
MAX_VOLUME = 140   # amplificação máxima permitida (%), configurável em [ferramentas] volume_max


def _volume_max(cfg: dict) -> int:
    bruto = cfg.get("ferramentas", {}).get("volume_max", MAX_VOLUME)
    try:
        return max(100, min(150, int(bruto)))
    except (TypeError, ValueError):
        return MAX_VOLUME


def ativas(cfg: dict) -> bool:
    return bool(cfg.get("ferramentas", {}).get("ativo", False))


pc_ativo = pc.ativo  # a mesma checagem do claps


def _nome_do_comando(c: dict, chave: str) -> str:
    """"Abrindo o VS Code, senhor." -> "o VS Code"; sem "Abrindo", a chave."""
    m = re.match(r"\s*abrindo\s+(.+?)(?:\s*,\s*senhor)?[.!]*\s*$", str(c.get("resposta", "")),
                 re.IGNORECASE)
    return m.group(1) if m else chave


def definicoes(cfg: dict, repo_lembretes: lembretes.RepositorioLembretes | None = None) -> list[dict]:
    """As ferramentas no formato OpenAI (`tools` do /v1/chat/completions).
    As de lembretes só entram com `repo_lembretes`."""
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
    vol_max = _volume_max(cfg)
    tools.append({"type": "function", "function": {
        "name": "volume",
        "description": (f"Consulta ou muda o volume do som do computador (0 a {vol_max}%). "
                        "Use acao='consultar' para saber o volume atual; 'definir' com nivel "
                        "para um valor exato (ex.: 'diminui para 20%' -> acao='definir', nivel=20)."),
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": list(_ACOES_VOLUME)},
            "nivel": {"type": "integer", "description": f"0 a {vol_max}, só com definir"}},
            "required": ["acao"]}}})
    if pc_ativo(cfg):
        tools.append({"type": "function", "function": {
            "name": "nao_perturbe",
            "description": "Liga ou desliga o modo não perturbe (notificações) do computador.",
            "parameters": {"type": "object", "properties": {
                "ligado": {"type": "boolean", "description": "true liga, false desliga"}},
                "required": ["ligado"]}}})
        tools.append({"type": "function", "function": {
            "name": "bloquear_tela",
            "description": "Bloqueia a tela do computador.",
            "parameters": {"type": "object", "properties": {}}}})
        tools.append({"type": "function", "function": {
            "name": "fone_bluetooth",
            "description": "Conecta ou desconecta o fone Bluetooth do senhor.",
            "parameters": {"type": "object", "properties": {
                "conectar": {"type": "boolean", "description": "true conecta, false desconecta"}},
                "required": ["conectar"]}}})
        tools.append({"type": "function", "function": {
            "name": "energia",
            "description": ("Desliga ou reinicia o computador/notebook (só o computador; "
                            "música e vídeo são com midia). O código pede confirmação ao senhor."),
            "parameters": {"type": "object", "properties": {
                "acao": {"type": "string", "enum": list(_ACOES_ENERGIA)}},
                "required": ["acao"]}}})
    tools.append({"type": "function", "function": {
        "name": "midia",
        "description": ("Controla a música ou o vídeo que está tocando: pausar, continuar, "
                        "proxima, anterior, ou tocando (diz o que está tocando)."),
        "parameters": {"type": "object", "properties": {
            "acao": {"type": "string", "enum": list(_ACOES_MIDIA)}}, "required": ["acao"]}}})
    if repo_lembretes is not None:
        tools.append({"type": "function", "function": {
            "name": "criar_lembrete",
            "description": ("Cria um lembrete falado (aviso por voz na hora marcada). NÃO é compromisso "
                            "da agenda. `quando` é a data e hora locais no formato ISO "
                            "AAAA-MM-DDTHH:MM (ex.: 2026-12-02T03:25), calculada a partir da data e hora "
                            "que vêm no início da mensagem; ou use `minutos` para 'daqui a X minutos'. "
                            "Informe exatamente um dos dois. `texto` é o que lembrar, curto, sem a hora."),
            "parameters": {"type": "object", "properties": {
                "texto": {"type": "string", "description": "o que lembrar (até 120 caracteres)"},
                "quando": {"type": "string", "description": "AAAA-MM-DDTHH:MM, horário local"},
                "minutos": {"type": "integer",
                            "description": f"daqui a quantos minutos (1 a {MAX_MINUTOS_LEMBRETE})"}},
                "required": ["texto"]}}})
        tools.append({"type": "function", "function": {
            "name": "listar_lembretes",
            "description": "Diz os lembretes pendentes do senhor.",
            "parameters": {"type": "object", "properties": {}}}})
        tools.append({"type": "function", "function": {
            "name": "cancelar_lembrete",
            "description": "Cancela o último lembrete criado (só um; não cancela todos).",
            "parameters": {"type": "object", "properties": {}}}})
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


def _sem_repetidas(chamadas: list[dict]) -> list[dict]:
    """Tira chamadas repetidas (mesmo nome e mesmos argumentos), mantendo a ordem."""
    vistas, unicas = set(), []
    for c in chamadas:
        try:
            chave = (str((c.get("function") or {}).get("name", "")),
                     json.dumps(_argumentos(c), sort_keys=True))
        except (ValueError, TypeError, AttributeError):
            chave = None  # inválida: fica, e o laço responde o erro
        if chave is None or chave not in vistas:
            unicas.append(c)
            if chave is not None:
                vistas.add(chave)
    return unicas


def executar(cfg: dict, chamadas: list[dict], fala: str,
             executar_cmd: Callable[[Comando], None] = executar_comando,
             pedir_confirmacao: Callable[[str], str] | None = None,
             repo_lembretes: lembretes.RepositorioLembretes | None = None) -> list[tuple[str, str]]:
    """Executa até MAX_CHAMADAS `tool_calls` e devolve [(nome, resposta falada)].
    `executar_cmd` roda os Comando (argv fixo, sem shell); o claps passa o dele.

    Nome fora da lista ou argumento inválido vira uma resposta de erro, sem executar.
    Com negação na fala do senhor, nada que muda o PC roda.
    `energia` nunca executa: com `pedir_confirmacao` devolve a pergunta dele (o claps
    guarda a pendência e só agenda depois do "sim"); sem ele, NAO_CONSIGO. Só pergunta
    se for a ÚNICA chamada da resposta.
    Lembretes: sem `repo_lembretes`, NAO_CONSIGO; criar/cancelar não rodam com negação.
    """
    # "não perturbe" vira um token só: o "não" dele não é negação.
    negado = bool(_NEGACOES & set(pc.normalizar_np(fala).split()))
    chamadas = _sem_repetidas(chamadas)
    energia_sozinha = len(chamadas) == 1  # contando todas, até as além de MAX_CHAMADAS
    feitas: list[tuple[str, str]] = []
    for chamada in chamadas[:MAX_CHAMADAS]:
        nome = str((chamada.get("function") or {}).get("name", ""))
        if nome not in NOMES:
            feitas.append(("desconhecida", "Não sei fazer isso ainda, senhor."))
            continue
        try:
            args = _argumentos(chamada)
            somente_leitura = (nome == "estado_do_pc"
                               or (nome == "volume" and args.get("acao") == "consultar")
                               or (nome == "midia" and args.get("acao") == "tocando")
                               or nome == "listar_lembretes")
            if nome in _NOMES_PC and not pc_ativo(cfg):
                feitas.append((nome, NAO_CONSIGO))
                continue
            if nome in NOMES_LEMBRETE and repo_lembretes is None:
                feitas.append((nome, NAO_CONSIGO))
                continue
            if negado and not somente_leitura:
                feitas.append((nome, "Certo, senhor."))
                continue
            if nome == "energia":
                feitas.append((nome, _energia(args, pedir_confirmacao, energia_sozinha)))
                continue
            if nome in NOMES_LEMBRETE:
                feitas.append((nome, _lembrete(nome, cfg, args, repo_lembretes)))
                continue
            feitas.append((nome, _FUNCOES[nome](cfg, args, executar_cmd)))
        except lembretes.LimiteLembretesError:
            feitas.append((nome, "Você já atingiu o limite de lembretes pendentes, senhor."))
        except ValueError as e:
            print(f"  ⚠ ferramenta {nome}: {e}")  # o erro, nunca os argumentos
            feitas.append((nome, "Não entendi o pedido, senhor."))
        except (RuntimeError, OSError, subprocess.SubprocessError, sqlite3.Error) as e:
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


def _ler_volume() -> tuple[int, bool]:
    saida = _wpctl("get-volume", ALVO_SOM)
    m = re.search(r"Volume:\s*([\d.]+)", saida)
    if not m:
        raise RuntimeError("volume ilegível")
    return round(float(m.group(1)) * 100), "[MUTED]" in saida


def volume_atual() -> int:
    return _ler_volume()[0]


def _volume(cfg: dict, args: dict, _executar_cmd=None) -> str:
    acao = args.get("acao")
    if acao not in _ACOES_VOLUME:
        raise ValueError("ação de volume fora da lista")
    if acao == "consultar":
        atual, mudo = _ler_volume()
        return f"O volume está em {atual} por cento{', no mudo' if mudo else ''}, senhor."
    if acao == "mudo":
        _wpctl("set-mute", ALVO_SOM, "1")
        return "Som desligado, senhor."
    if acao == "tirar_mudo":
        _wpctl("set-mute", ALVO_SOM, "0")
        return "Som ligado, senhor."
    vol_max = _volume_max(cfg)
    if acao == "definir":
        nivel = args.get("nivel")
        if isinstance(nivel, bool) or not isinstance(nivel, (int, float)):
            raise ValueError("nível ausente")
        pedido = int(nivel)
    else:
        pedido = volume_atual() + (PASSO_VOLUME if acao == "aumentar" else -PASSO_VOLUME)
    alvo = max(0, min(vol_max, pedido))
    _wpctl("set-mute", ALVO_SOM, "0")
    _wpctl("set-volume", ALVO_SOM, f"{alvo / 100:.2f}")
    if pedido > vol_max:
        return f"O limite máximo é {vol_max} por cento. Volume em {alvo} por cento, senhor."
    return f"Volume em {alvo} por cento, senhor."


# --- PC e mídia: validação estrita, execução em pc.py / midia.py -----------------------

def _bool(args: dict, chave: str) -> bool:
    valor = args.get(chave)
    if not isinstance(valor, bool):
        raise ValueError(f"{chave} precisa ser booleano")
    return valor


def _nao_perturbe(cfg: dict, args: dict, _executar_cmd=None) -> str:
    ligado = _bool(args, "ligado")
    return pc.executar("nao_perturbe_on" if ligado else "nao_perturbe_off", cfg.get("pc", {}))


def _bloquear_tela(cfg: dict, args: dict, _executar_cmd=None) -> str:
    return pc.executar("bloquear", cfg.get("pc", {}))


def _fone_bluetooth(cfg: dict, args: dict, _executar_cmd=None) -> str:
    conectar = _bool(args, "conectar")
    return pc.executar("fone_conectar" if conectar else "fone_desconectar", cfg.get("pc", {}))


def _energia(args: dict, pedir_confirmacao: Callable[[str], str] | None,
             sozinha: bool) -> str:
    """Só valida e PERGUNTA (pelo claps); nunca agenda nem executa nada."""
    acao = args.get("acao")
    if not isinstance(acao, str) or acao not in _ACOES_ENERGIA:
        raise ValueError("ação de energia fora da lista")
    if pedir_confirmacao is None:
        return NAO_CONSIGO
    if not sozinha:
        return ENERGIA_SOZINHA
    return pedir_confirmacao(acao)


def _midia(_cfg: dict, args: dict, _executar_cmd=None) -> str:
    acao = args.get("acao")
    if not isinstance(acao, str) or acao not in _ACOES_MIDIA:
        raise ValueError("ação de mídia fora da lista")
    return midia.executar(acao)


# --- lembretes: validação estrita; o texto do lembrete nunca vai para o log -------------

def _quando_lembrete(args: dict, agora: datetime) -> float | str:
    """Epoch do lembrete, ou uma frase de recusa. ValueError se os argumentos forem inválidos."""
    quando, minutos = args.get("quando"), args.get("minutos")
    if (quando is None) == (minutos is None):
        raise ValueError("informe quando ou minutos, só um")
    if minutos is not None:
        if isinstance(minutos, bool) or not isinstance(minutos, int) \
                or not 1 <= minutos <= MAX_MINUTOS_LEMBRETE:
            raise ValueError("minutos fora de 1..10080")
        return (agora + timedelta(minutes=minutos)).timestamp()
    if not isinstance(quando, str) or not _ISO_LOCAL.fullmatch(quando):
        raise ValueError("quando fora do formato AAAA-MM-DDTHH:MM")
    alvo = datetime.fromisoformat(quando).replace(tzinfo=agora.tzinfo)  # ValueError se a data não existe
    if alvo < agora - timedelta(minutes=1):
        return "Esse horário já passou, senhor."
    if alvo > agora + timedelta(days=MAX_DIAS_LEMBRETE):
        return "Só marco lembretes de até um ano, senhor."
    return alvo.timestamp()


def _lembrete(nome: str, cfg: dict, args: dict,
              repo: lembretes.RepositorioLembretes) -> str:
    agora = agora_no_fuso(cfg.get("servidor", {}).get("fuso") or "America/Manaus")
    if nome == "listar_lembretes":
        return lembretes.formatar_lista(repo.listar_pendentes(), agora)
    if nome == "cancelar_lembrete":
        return lembretes.formatar_cancelamento(0 if repo.cancelar_ultimo() is None else 1)
    texto = args.get("texto")
    if (not isinstance(texto, str) or not texto.strip() or len(texto) > MAX_TEXTO_LEMBRETE
            or len(texto.splitlines()) > 1):
        raise ValueError("texto do lembrete vazio, longo ou com quebra de linha")
    quando = _quando_lembrete(args, agora)
    if isinstance(quando, str):
        return quando
    repo.adicionar(quando, texto.strip(), tipo="lembrete")
    return lembretes.formatar_confirmacao(quando, agora)


_FUNCOES = {"abrir_programa": _abrir_programa, "pesquisar_na_internet": _pesquisar,
            "estado_do_pc": _estado_do_pc, "volume": _volume,
            "nao_perturbe": _nao_perturbe, "bloquear_tela": _bloquear_tela,
            "fone_bluetooth": _fone_bluetooth, "midia": _midia}
