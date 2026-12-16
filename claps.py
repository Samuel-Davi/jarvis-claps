#!/usr/bin/env python3
"""jarvis-claps — ativador por duas palmas para o OpenJarvis local.

Fluxo: escuta o microfone (só mede volume, nada vai para o disco) -> detecta
duas palmas -> bipe -> grava a fala na memória até o silêncio -> transcreve em
/v1/speech/transcribe -> envia o texto para /v1/chat/completions -> imprime.

O áudio vem do `pw-record` (PipeWire) como PCM cru por pipe. Só fala com
127.0.0.1. Uso:

    .venv/bin/python claps.py                 # escuta e ativa
    .venv/bin/python claps.py --calibrar      # mede ruído, palmas e fala
    .venv/bin/python claps.py --calibrar --salvar
    .venv/bin/python claps.py --testar-servidor   # não usa o microfone
    .venv/bin/python claps.py --testar-voz "Olá"  # só a voz (Piper), sem microfone nem servidor
    .venv/bin/python claps.py --salvar-audio      # também salva cada WAV enviado em debug_audio/
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import re
import shutil
import signal
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import tomllib
import unicodedata
import urllib.error
import urllib.request
import uuid
import wave
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

HOST = "127.0.0.1"  # fixo de propósito: nunca falar com outra máquina
PASTA = Path(__file__).resolve().parent
CONFIG_PADRAO = PASTA / "config.toml"

# Módulos irmãos (sessao.py, tela.py), mesmo com `python -I` (que não põe a pasta do script no path).
if str(PASTA) not in sys.path:
    sys.path.insert(0, str(PASTA))
from sessao import (FiltroTranscricao, Memoria, achar_comando, afirma_acao, agora_no_fuso,  # noqa: E402
                    carregar_comandos, com_data, eh_desarmar, eh_despertar, eh_encerramento,
                    eh_parar, eh_repetir, em_servico, escopos_ativos, executar_comando,
                    encurtar_resposta, expandir_abrir, fechar_escopos, pedido_fechar,
                    pedido_fechar_aba, prefixo_data, rotulo_comando, saudacao, url_comando)
import agenda  # noqa: E402
import acoes  # noqa: E402
import ferramentas  # noqa: E402
import lembretes  # noqa: E402
import midia  # noqa: E402
import notificacoes  # noqa: E402
import tempo  # noqa: E402
import briefing  # noqa: E402
import painel  # noqa: E402
import pc  # noqa: E402
import routinely  # noqa: E402
import voz_fish  # noqa: E402
import llm_nuvem  # noqa: E402
import memoria_fatos  # noqa: E402
import skills  # noqa: E402
import mcp_voz  # noqa: E402
import permissoes  # noqa: E402
import rag_fts  # noqa: E402
import uso_claude  # noqa: E402

if TYPE_CHECKING:  # só para as anotações; tela.py é importado tarde em iniciar_tela
    from tela import Tela

# Ignora HTTP_PROXY/HTTPS_PROXY do ambiente: as requisições vão direto ao localhost.
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
# Resposta local para texto que o Whisper transcreveu com confiança baixa ([filtro] min_logprob).
NAO_ENTENDI = "Não entendi, senhor. Pode repetir?"
# Desligar/reiniciar junto com outra pergunta ("desliga o pc e cancela todos os lembretes"):
# um "sim" serviria às duas, então a de desligar é retirada e precisa vir sozinha.
PC_UM_DE_CADA_VEZ = ferramentas.ENERGIA_SOZINHA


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


# ---------------------------------------------------------------------------
# Áudio (PipeWire)
# ---------------------------------------------------------------------------

def fone_conectado() -> bool | None:
    """True/False pela rota de saída "Headphones"/"Headset" das placas ALSA (pw-dump,
    ~20 ms); None se não der para saber (sem pw-dump ou sem rota de fone)."""
    try:
        r = subprocess.run(["pw-dump"], capture_output=True, timeout=3, check=True)
        objetos = json.loads(r.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    disponivel = None
    for o in objetos:
        info = o.get("info") or {}
        if not str(o.get("type", "")).endswith("Device"):
            continue
        for rota in (info.get("params") or {}).get("EnumRoute") or []:
            nome = str(rota.get("name", "")).lower()
            if rota.get("direction") == "Output" and ("headphone" in nome or "headset" in nome):
                if rota.get("available") == "yes":
                    return True
                if rota.get("available") == "no":
                    disponivel = False
    return disponivel


class Microfone:
    """Lê blocos de PCM s16 mono do `pw-record` por pipe. Nada é escrito em disco."""

    def __init__(self, cfg: dict):
        a = cfg["audio"]
        self.taxa = int(a["taxa_hz"])
        self.amostras_bloco = int(self.taxa * a["bloco_ms"] / 1000)
        self.bytes_bloco = self.amostras_bloco * 2
        self.dispositivo = a.get("dispositivo", "")
        self.sem_fone = a.get("microfone_sem_fone", "")
        self.alvo = ""  # o --target usado na última abertura ("" = padrão do PipeWire)
        self.proc: subprocess.Popen | None = None
        self.amostras_lidas = 0

    @property
    def tempo(self) -> float:
        """Tempo do stream em segundos, contado pelas amostras lidas."""
        return self.amostras_lidas / self.taxa

    def escolher_alvo(self) -> str:
        """[audio] dispositivo, se houver; senão microfone_sem_fone quando o fone está
        desconectado (a entrada do fone fica muda sem ele); senão o padrão do PipeWire."""
        if self.dispositivo:
            return self.dispositivo
        if self.sem_fone and fone_conectado() is False:
            return self.sem_fone
        return ""

    def abrir(self) -> None:
        if os.environ.get("JARVIS_SEM_MICROFONE") == "1":
            raise RuntimeError("microfone real bloqueado (JARVIS_SEM_MICROFONE=1)")
        cmd = ["pw-record", "--rate", str(self.taxa), "--channels", "1",
               "--format", "s16", "--raw"]
        self.alvo = self.escolher_alvo()
        if self.alvo:
            cmd += ["--target", self.alvo]
        cmd.append("-")
        # Sessão própria: o Ctrl+C chega só ao Python, que encerra o processo em fechar().
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     start_new_session=True)
        self.amostras_lidas = 0

    def fechar(self) -> None:
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None

    def ler_bloco(self) -> np.ndarray:
        """Retorna um bloco como float32 em [-1, 1]."""
        assert self.proc is not None and self.proc.stdout is not None
        dados = self.proc.stdout.read(self.bytes_bloco)
        if len(dados) < self.bytes_bloco:
            raise RuntimeError("pw-record parou de enviar áudio (microfone indisponível?)")
        self.amostras_lidas += self.amostras_bloco
        return np.frombuffer(dados, dtype="<i2").astype(np.float32) / 32768.0

    def descartar(self, segundos: float) -> None:
        fim = self.tempo + segundos
        while self.tempo < fim:
            self.ler_bloco()

    def __enter__(self):
        self.abrir()
        return self

    def __exit__(self, *exc):
        self.fechar()


class EscutaContinua:
    """Microfone aberto a sessão inteira, lido por uma thread: o pipe do pw-record nunca
    enche e não há reabertura nem transitório a cada turno.

    Fica muda (blocos lidos e jogados fora) desde a abertura e depois de silenciar(),
    e até o instante passado a ouvir() (fim da fala/bipe + eco). Os blocos aceitos vão
    para uma fila limitada a `fila_max_s`; se ela encher, os mais antigos saem. Tem a
    interface que gravar_fala usa (ler_bloco, tempo, taxa, amostras_bloco); `tempo`
    conta só os blocos entregues, então os trechos mudos não aparecem como espera.
    """

    def __init__(self, mic: "Microfone", fila_max_s: float = 2.0):
        self.mic = mic
        self.taxa, self.amostras_bloco = mic.taxa, mic.amostras_bloco
        self._fila: deque[np.ndarray] = deque(
            maxlen=max(1, int(fila_max_s * mic.taxa / mic.amostras_bloco)))
        self._cond = threading.Condition()
        self._mudo = True
        self._aceitar_em = 0.0  # time.monotonic() a partir do qual os blocos valem
        self._entregues = 0
        self.perdidos_fila = 0  # blocos descartados por fila cheia (consumidor atrasado)
        # Vigia (Jarvis falando ou pensando): cada bloco vai ao Interruptor; os últimos
        # `pre_fala_s` ficam guardados para não cortar o começo do novo pedido.
        self._vigia: "Interruptor | None" = None
        self._pre: deque[np.ndarray] = deque(maxlen=self._fila.maxlen)
        self.interrompido = threading.Event()
        self.motivo_interrupcao: str | None = None
        self._erro: BaseException | None = None
        self._parar = False
        mic.abrir()
        self._thread = threading.Thread(target=self._rodar, name="escuta", daemon=True)
        self._thread.start()

    @property
    def tempo(self) -> float:
        return self._entregues * self.amostras_bloco / self.taxa

    def _rodar(self) -> None:
        try:
            while not self._parar:
                bloco = self.mic.ler_bloco()
                with self._cond:
                    if self._vigia is not None:
                        self._pre.append(bloco)
                        motivo = self._vigia.processar(bloco, self.mic.tempo)
                        if motivo:
                            self._vigia = None
                            self.motivo_interrupcao = motivo
                            if motivo == "voz":
                                # o senhor já está falando: a gravação começa pelo que veio antes
                                self._fila.clear()
                                self._fila.extend(self._pre)
                                self._mudo, self._aceitar_em = False, 0.0
                                self._cond.notify()
                            self.interrompido.set()
                        continue
                    if self._mudo or time.monotonic() < self._aceitar_em:
                        continue  # fala do Jarvis, eco, bipe, STT/LLM: descartado
                    if len(self._fila) == self._fila.maxlen:
                        self.perdidos_fila += 1
                    self._fila.append(bloco)
                    self._cond.notify()
        except BaseException as e:  # pw-record caiu: ler_bloco() repassa o erro
            with self._cond:
                self._erro = e
                self._cond.notify_all()

    def silenciar(self) -> None:
        """Para de aceitar áudio (durante STT, LLM e fala) e esvazia a fila."""
        with self._cond:
            self._mudo = True
            self._fila.clear()

    def vigiar(self, interruptor: "Interruptor", pre_fala_s: float = 0.6) -> None:
        """Enquanto o Jarvis fala ou pensa: nada vai para a fila, mas cada bloco passa pelo
        `interruptor`. Ao interromper, `interrompido` é setado; com "voz", a escuta já
        volta a aceitar áudio, começando pelos últimos `pre_fala_s` guardados."""
        n = max(1, int(pre_fala_s * self.taxa / self.amostras_bloco))
        with self._cond:
            self._fila.clear()
            self._mudo = True
            self._pre = deque(maxlen=min(n, self._fila.maxlen or n))
            self.interrompido.clear()
            self.motivo_interrupcao = None
            self._vigia = interruptor

    def parar_vigia(self) -> str | None:
        """Desliga a vigia; devolve o motivo da interrupção ("palmas", "voz") ou None."""
        with self._cond:
            self._vigia = None
            return self.motivo_interrupcao

    def ouvir(self, aceitar_em: float) -> None:
        """Volta a aceitar blocos lidos a partir de `aceitar_em` (time.monotonic())."""
        with self._cond:
            self._vigia = None
            self._fila.clear()
            self._aceitar_em = aceitar_em
            self._mudo = False

    def ler_bloco(self) -> np.ndarray:
        with self._cond:
            while not self._fila:
                if self._erro is not None:
                    raise RuntimeError(f"pw-record parou de enviar áudio ({self._erro})")
                self._cond.wait(timeout=1.0)
            self._entregues += 1
            return self._fila.popleft()

    def fechar(self) -> None:
        self._parar = True
        self.mic.fechar()  # o read() da thread retorna curto e ela termina
        self._thread.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.fechar()


def medir(bloco: np.ndarray) -> tuple[float, float]:
    """(pico, rms) de um bloco, sem o DC offset do microfone (subtrai a média do bloco)."""
    ac = bloco - bloco.mean()
    return float(np.max(np.abs(ac))), float(np.sqrt(np.mean(ac * ac)))


class MedianaMovel:
    """Mediana dos últimos `n` valores (com menos valores no início, usa os que houver).

    Com n=5, picos de até 2 blocos (ex.: tecla, clique) não alteram o resultado.
    """

    def __init__(self, n: int):
        self.valores: deque[float] = deque(maxlen=max(1, int(n)))

    def adicionar(self, valor: float) -> float:
        self.valores.append(valor)
        return statistics.median(self.valores)


def suavizar(valores: list[float], n: int) -> list[float]:
    mm = MedianaMovel(n)
    return [mm.adicionar(v) for v in valores]


def tocar_bipe(cfg: dict) -> None:
    b = cfg["bipe"]
    if not b.get("ativo", True):
        return
    taxa = 48000
    n = int(taxa * b["duracao_ms"] / 1000)
    t = np.arange(n) / taxa
    onda = np.sin(2 * math.pi * b["freq_hz"] * t) * float(b["volume"])
    rampa = min(n // 2, int(taxa * 0.01))  # 10 ms de fade para não estalar
    if rampa:
        env = np.ones(n)
        env[:rampa] = np.linspace(0, 1, rampa)
        env[-rampa:] = np.linspace(1, 0, rampa)
        onda *= env
    pcm = (np.clip(onda, -1, 1) * 32767).astype("<i2").tobytes()
    try:
        subprocess.run(["pw-play", "--rate", str(taxa), "--channels", "1",
                        "--format", "s16", "--raw", "-"],
                       input=pcm, stderr=subprocess.DEVNULL, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        print("\a", end="", flush=True)


# ---------------------------------------------------------------------------
# Voz (Piper TTS, local)
# ---------------------------------------------------------------------------

_RE_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_RE_LINK = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_RE_URL = re.compile(r"https?://\S+")
_RE_INICIO_LINHA = re.compile(r"^\s*(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)", re.MULTILINE)
# Asterisco/sublinhado só como marcação (colados a palavra de um lado só): "3*4" e snake_case ficam.
_RE_MARCAS = re.compile(r"\*\*|__|~~|`+|(?<!\w)[*_](?=\S)|(?<=\S)[*_](?!\w)")
_RE_SEPARADOR_TABELA = re.compile(r"[\s|:\-]+")
_INVISIVEIS = {"\ufe0e", "\ufe0f", "\u200d"}  # seletores de variação e ZWJ (emojis)


def limpar_para_fala(texto: str) -> str:
    """Remove pensamento, markdown, URLs, emojis e símbolos, deixando texto falável."""
    texto = _RE_THINK.sub(" ", texto)
    texto = _RE_LINK.sub(r"\1", texto)
    texto = _RE_URL.sub(" ", texto)
    texto = _RE_INICIO_LINHA.sub("", texto)
    texto = _RE_MARCAS.sub("", texto)
    texto = "".join(
        ch for ch in texto
        if ch not in _INVISIVEIS and unicodedata.category(ch) not in ("So", "Sk", "Cs", "Co")
    )
    linhas = []
    for linha in texto.splitlines():
        linha = linha.strip()
        if not linha or _RE_SEPARADOR_TABELA.fullmatch(linha):
            continue
        linha = linha.strip("|").replace("|", ",").strip()
        # Linha sem pontuação final vira frase, para o Piper pausar entre elas.
        linhas.append(linha if linha[-1] in ".!?…:;," else linha + ".")
    return re.sub(r"\s+([,.;:!?])", r"\1", re.sub(r"\s+", " ", " ".join(linhas))).strip()


def _encerrar(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


QUADRO_NIVEL_S = 0.05   # um nível de voz a cada 50 ms (~20 por segundo)
LATENCIA_PLAY_S = 0.12  # atraso aproximado entre escrever no pw-play e sair no alto-falante


def niveis_por_quadro(audio: np.ndarray, taxa: int, quadro_s: float = QUADRO_NIVEL_S) -> list[float]:
    """RMS de cada quadro de `quadro_s` no ritmo em que o áudio vai tocar, normalizado 0..1."""
    n = max(1, int(taxa * quadro_s))
    k = len(audio) // n
    if k == 0:
        return []
    q = np.asarray(audio[: k * n], dtype=np.float32).reshape(k, n)
    return np.minimum(1.0, np.sqrt((q * q).mean(axis=1)) / 0.25).round(3).tolist()


class _AgendaNiveis:
    """Publica o nível de cada quadro da fala no instante em que ele deve estar tocando.

    O pw-play recebe frases inteiras (o pipe guarda ~1,5 s), então o nível não pode
    sair na hora da escrita: cada quadro ganha um horário na linha do tempo da fala.
    """

    def __init__(self, ao_nivel: Callable[[float], None]):
        self._ao_nivel = ao_nivel
        self._fila: deque[tuple[float, float]] = deque()
        self._cond = threading.Condition()
        self._fim = False
        self._thread = threading.Thread(target=self._rodar, name="niveis-voz", daemon=True)
        self._thread.start()

    def agendar_bloco(self, audio: np.ndarray, taxa: int, fim_previsto: float) -> float:
        """Agenda os quadros do bloco depois do que já está na fila; retorna o novo fim."""
        inicio = max(time.monotonic() + LATENCIA_PLAY_S, fim_previsto)
        niveis = niveis_por_quadro(audio, taxa)
        with self._cond:
            self._fila.extend((inicio + i * QUADRO_NIVEL_S, v) for i, v in enumerate(niveis))
            self._cond.notify()
        return inicio + len(niveis) * QUADRO_NIVEL_S

    def encerrar(self) -> None:
        """Chamado quando a reprodução já acabou (ou foi interrompida): o que sobrou na
        fila está atrasado e é descartado; o zero final sai sempre por último."""
        with self._cond:
            self._fila.clear()
            self._fim = True
            self._cond.notify()
        self._thread.join(timeout=2)
        self._ao_nivel(0.0)

    def _rodar(self) -> None:
        while True:
            with self._cond:
                while not self._fila and not self._fim:
                    self._cond.wait()
                if not self._fila:
                    return
                instante, valor = self._fila[0]
                espera = instante - time.monotonic()
                if espera > 0:
                    self._cond.wait(espera)
                    continue
                self._fila.popleft()
            try:
                self._ao_nivel(valor)
            except Exception:  # a tela nunca pode derrubar a fala
                pass


TOM_MIN, TOM_MAX = 0.8, 1.0


class Voz:
    """Piper TTS local. Toca por pipe no pw-play, frase por frase; nada vai para o disco.

    `tom` < 1 deixa a voz mais grave: o pw-play toca a uma taxa menor que a do
    modelo (taxa * tom) e a síntese é acelerada na mesma proporção
    (length_scale * tom), para a duração final ficar parecida.
    """

    def __init__(self, cfg: dict, verboso: bool = False, tom: float | None = None,
                 velocidade: float | None = None, voz: str | None = None):
        v = cfg["voz"]
        nome = voz or v["modelo"]  # --voz sobrepõe [voz] modelo
        self.verboso = verboso
        tom = float(v.get("tom", 1.0) if tom is None else tom)
        velocidade = float(v.get("velocidade", 1.0) if velocidade is None else velocidade)
        if not TOM_MIN <= tom <= TOM_MAX:
            ajustado = min(TOM_MAX, max(TOM_MIN, tom))
            print(f"  ⚠ tom {tom} fora de [{TOM_MIN}, {TOM_MAX}]; usando {ajustado}")
            tom = ajustado
        if velocidade <= 0:
            raise RuntimeError(f"velocidade precisa ser > 0 (recebi {velocidade})")
        self.tom = tom
        if Path(nome).name != nome:
            raise RuntimeError(f"nome de voz inválido: {nome!r} (use só o nome, sem pasta)")
        pasta = PASTA / v.get("pasta", "voices")
        modelo = pasta / f"{nome}.onnx"
        if not modelo.is_file() or not modelo.with_suffix(".onnx.json").is_file():
            baixadas = sorted(p.stem for p in pasta.glob("*.onnx")
                              if p.with_suffix(".onnx.json").is_file()) if pasta.is_dir() else []
            raise RuntimeError(f"voz não encontrada: {modelo} (e o .onnx.json). "
                               f"Baixadas em {pasta}: {', '.join(baixadas) or 'nenhuma'}")
        try:
            from piper import PiperVoice, SynthesisConfig
        except ImportError as e:
            raise RuntimeError(f"piper-tts não está instalado no venv ({e})") from None
        if shutil.which("pw-play") is None:
            raise RuntimeError("pw-play não encontrado (precisa do PipeWire)")
        t0 = time.monotonic()
        self.voz = PiperVoice.load(str(modelo))
        self.taxa_modelo = int(self.voz.config.sample_rate)  # 22050 para pt_BR-faber-medium
        self.taxa = round(self.taxa_modelo * tom)  # taxa entregue ao pw-play
        self.syn = SynthesisConfig(length_scale=velocidade * tom,
                                   volume=float(v.get("volume", 1.0)))
        if verboso:
            print(f"  voz {nome} carregada em {time.monotonic() - t0:.2f}s "
                  f"({self.taxa_modelo} Hz); tom {tom:.2f} -> pw-play {self.taxa} Hz, "
                  f"velocidade {velocidade:.2f} -> length_scale {velocidade * tom:.3f}")

    def falar(self, texto: str, ao_nivel: Callable[[float], None] | None = None,
              parar: threading.Event | None = None) -> bool:
        """Fala e só retorna quando o áudio termina. Ctrl+C para a fala e propaga.

        Com `ao_nivel`, publica o nível (0..1) da voz a cada 50 ms, no ritmo da reprodução.
        Com `parar`, encerra o pw-play assim que o evento for setado (interrupção) e
        devolve True; senão False.
        """
        self.ultima_medida = None  # zera antes de qualquer retorno: o turno não reusa a anterior
        texto = limpar_para_fala(texto)
        if not texto:
            return False
        blocos = ((b.audio_float_array, b.audio_int16_bytes)
                  for b in self.voz.synthesize(texto, syn_config=self.syn))
        return self._tocar(blocos, self.taxa, ao_nivel, parar)

    def _tocar(self, blocos, taxa: int, ao_nivel: Callable[[float], None] | None = None,
               parar: threading.Event | None = None) -> bool:
        """Toca blocos (float32 -1..1, bytes s16le) a `taxa` Hz; mede e devolve se foi
        interrompida. Serve ao Piper e ao Fish Audio (VozComReserva)."""
        self.ultima_medida = None
        # Sessão própria: quem encerra o pw-play no Ctrl+C é o Python (em _encerrar).
        player = subprocess.Popen(
            ["pw-play", "--rate", str(taxa), "--channels", "1",
             "--format", "s16", "--raw", "-"],
            stdin=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        assert player.stdin is not None
        t0 = time.monotonic()
        primeiro: float | None = None
        sintese = 0.0  # só o tempo gasto gerando áudio, sem a espera do pipe
        amostras = 0
        agenda = _AgendaNiveis(ao_nivel) if ao_nivel is not None else None
        fim_previsto = 0.0
        t_som: float | None = None  # quando o 1º áudio deve sair no alto-falante
        fim = threading.Event()
        if parar is not None:
            # Encerra o pw-play de outra thread: a escrita no pipe pode estar bloqueada
            # (cabe ~1,5 s de áudio), e a interrupção não deve esperar por ela.
            def _vigiar_parada() -> None:
                while not fim.is_set():
                    if parar.wait(0.05):
                        _encerrar(player)
                        return
            threading.Thread(target=_vigiar_parada, name="parar-voz", daemon=True).start()
        interrompida = lambda: parar is not None and parar.is_set()  # noqa: E731
        frases = iter(blocos)
        try:
            while not interrompida():
                t1 = time.monotonic()
                try:
                    bloco = next(frases)
                except StopIteration:
                    break
                sintese += time.monotonic() - t1
                if primeiro is None:
                    primeiro = time.monotonic() - t0
                    t_som = time.monotonic() + LATENCIA_PLAY_S
                if agenda is not None:
                    fim_previsto = agenda.agendar_bloco(bloco[0], taxa, fim_previsto)
                dados = bloco[1]
                amostras += len(dados) // 2
                try:
                    player.stdin.write(dados)
                    player.stdin.flush()
                except (BrokenPipeError, ValueError):
                    if interrompida():
                        break  # pw-play encerrado pela interrupção
                    raise
            try:
                player.stdin.close()
            except (BrokenPipeError, ValueError):
                if not interrompida():
                    raise
            player.wait()
            if agenda is not None:
                agenda.encerrar()
        except BaseException:
            _encerrar(player)
            if agenda is not None:
                agenda.encerrar()
            raise
        finally:
            fim.set()
            fechar = getattr(frases, "close", None)
            if fechar is not None:
                fechar()  # gerador do Fish: fecha a conexão se a fala parou no meio
        self.ultima_medida = {"primeiro_audio_s": primeiro, "sintese_s": sintese,
                              "audio_s": amostras / taxa, "t_som": t_som,
                              "interrompida": interrompida()}
        if self.verboso:
            dur = amostras / taxa
            if dur:
                print(f"  voz: 1º áudio em {primeiro:.2f}s, síntese {sintese:.2f}s, "
                      f"áudio {dur:.2f}s (RTF {sintese / dur:.2f})")
        return self.ultima_medida["interrompida"]


class VozComReserva:
    """Fish Audio enquanto houver crédito e conexão; a voz local (Piper) no resto.

    A troca é por fala: se o Fish não abrir o stream (402, rede, chave), esta fala
    já sai pelo Piper, sem repetir nada.
    """

    def __init__(self, fish: voz_fish.FishTTS, local: Voz, verboso: bool = False):
        self.fish, self.local, self.verboso = fish, local, verboso
        self.ultima_medida = None

    def falar(self, texto: str, ao_nivel: Callable[[float], None] | None = None,
              parar: threading.Event | None = None) -> bool:
        limpo = limpar_para_fala(texto)
        if limpo and self.fish.disponivel():
            try:
                resp = self.fish.abrir(limpo)
            except voz_fish.SemFish:
                pass
            else:
                interrompida = self.local._tocar(self.fish.blocos(resp), self.fish.taxa,
                                                 ao_nivel, parar)
                self.ultima_medida = self.local.ultima_medida
                if interrompida or self.ultima_medida["audio_s"] > 0:
                    return interrompida
                print("  ⚠ Fish Audio: resposta sem áudio; usando a voz local")
        interrompida = self.local.falar(texto, ao_nivel, parar)
        self.ultima_medida = self.local.ultima_medida
        return interrompida


def com_fish(cfg: dict, local: Voz, verboso: bool) -> "Voz | VozComReserva":
    fish = voz_fish.cliente(cfg.get("voz", {}), PASTA, verboso)
    if fish is None:
        return local
    print("  voz: Fish Audio (reserva: Piper)")
    return VozComReserva(fish, local, verboso)


def carregar_voz(cfg: dict, verboso: bool, tom: float | None = None,
                 velocidade: float | None = None,
                 voz: str | None = None) -> "Voz | VozComReserva | None":
    if not cfg.get("voz", {}).get("ativo", False):
        return None
    try:
        local = Voz(cfg, verboso, tom=tom, velocidade=velocidade, voz=voz)
    except Exception as e:
        print(f"⚠ Voz indisponível: {e}. Seguindo só com texto.")
        return None
    return com_fish(cfg, local, verboso)


# ---------------------------------------------------------------------------
# Detecção de palmas
# ---------------------------------------------------------------------------

class DetectorPalmas:
    """Duas palmas = dois picos curtos acima do limiar, separados por [min, max] s."""

    def __init__(self, cfg: dict):
        p = cfg["palmas"]
        self.limiar = float(p["limiar"])
        self.dur_max = p["duracao_max_ms"] / 1000
        self.int_min = float(p["intervalo_min_s"])
        self.int_max = float(p["intervalo_max_s"])
        self.reiniciar()

    def reiniciar(self) -> None:
        self.inicio_pico: float | None = None
        self.pico_longo = False
        self.ultima_palma: float | None = None

    def processar(self, pico: float, t: float) -> bool:
        """Recebe o pico do bloco que começa em `t`. Retorna True ao detectar duas palmas."""
        if pico >= self.limiar:
            if self.inicio_pico is None:
                self.inicio_pico = t
            elif t - self.inicio_pico > self.dur_max:
                self.pico_longo = True  # som sustentado (fala, música): não é palma
            return False

        if self.inicio_pico is None:
            return False
        inicio, longo = self.inicio_pico, self.pico_longo
        self.inicio_pico, self.pico_longo = None, False
        if longo:
            self.ultima_palma = None
            return False

        if self.ultima_palma is not None:
            intervalo = inicio - self.ultima_palma
            if intervalo < self.int_min:
                return False  # eco/rebote da mesma palma
            if intervalo <= self.int_max:
                self.ultima_palma = None
                return True
        self.ultima_palma = inicio
        return False


class Interruptor:
    """Decide, bloco a bloco, se o senhor interrompeu o Jarvis (falando ou pensando).

    "palmas": duas palmas ([interrupcao] palmas). "voz": RMS suavizado >= limiar_voz por
    voz_min_s seguidos, só quando `voz` (com o fone: o microfone não ouve o alto-falante).
    O primeiro `ignorar_s` é ignorado (começo da fala do Jarvis). Guarda o maior RMS
    suavizado visto (`rms_max`), para calibrar o limiar pelo -v.
    """

    def __init__(self, cfg: dict, voz: bool, taxa: int, amostras_bloco: int):
        it = cfg.get("interrupcao", {})
        self.palmas = DetectorPalmas(cfg) if it.get("palmas", True) else None
        self.voz = voz
        self.limiar = float(it.get("limiar_voz", 0.045))
        bloco_s = amostras_bloco / taxa
        self.min_blocos = max(1, math.ceil(float(it.get("voz_min_s", 0.3)) / bloco_s))
        self.ignorar_s = float(it.get("ignorar_s", 0.3))
        self.mm = MedianaMovel(int(cfg["gravacao"]["suavizacao_blocos"]))
        self.t0: float | None = None
        self.seguidos = 0
        self.rms_max = 0.0

    def processar(self, bloco: np.ndarray, t: float) -> str | None:
        if self.t0 is None:
            self.t0 = t
        pico, rms = medir(bloco)
        suave = self.mm.adicionar(rms)
        if t - self.t0 < self.ignorar_s:
            return None
        self.rms_max = max(self.rms_max, suave)
        if self.palmas is not None and self.palmas.processar(pico, t):
            return "palmas"
        if self.voz:
            self.seguidos = self.seguidos + 1 if suave >= self.limiar else 0
            if self.seguidos >= self.min_blocos:
                return "voz"
        return None


# ---------------------------------------------------------------------------
# Gravação após a ativação
# ---------------------------------------------------------------------------

def posicionar_apos_bipe(cfg: dict, mic: Microfone) -> None:
    """Toca o bipe com o microfone ainda aberto e descarta o trecho do stream que o contém.

    O pw-record continua escrevendo no pipe durante o bipe (cabem ~2 s); o áudio
    do bipe fica na fila e é descartado pelo relógio de amostras. Se o bipe
    demorar demais (pipe perto de encher), reabre o microfone e descarta o
    transitório de abertura.
    """
    g = cfg["gravacao"]
    t_stream = mic.tempo
    t0 = time.monotonic()
    tocar_bipe(cfg)
    decorrido = time.monotonic() - t0
    if decorrido > float(g["bipe_max_s"]):
        mic.fechar()
        mic.abrir()
        mic.descartar(float(g["descartar_abertura_s"]))
        return
    alvo = t_stream + decorrido + float(g["descartar_apos_bipe_s"])
    mic.descartar(max(0.0, alvo - mic.tempo))


PALMAS = object()  # sentinela de gravar_fala: duas palmas durante a espera pela fala
PEDIDO = object()  # sentinela de gravar_fala: `interromper` (pedido de permissão) antes da fala


class CapturaFala:
    """Captura incremental de fala por RMS suavizado (mediana móvel) e fim por silêncio.

    Reutilizada por `gravar_fala` (dentro da sessão) e por `modo_escuta` (despertar por voz).
    Com `max_fala_s` e `descartar_longa=True`, falas contínuas acima do limite (ex.: TV ou
    conversa longa) são descartadas sem transcrever e a captura aguarda o silêncio voltar.
    """

    def __init__(self, cfg: dict, taxa: int, amostras_bloco: int, *,
                 silencio_rms: float | None = None,
                 silencio_s: float | None = None,
                 max_fala_s: float | None = None,
                 descartar_longa: bool = False):
        g = cfg["gravacao"]
        self.taxa = int(taxa)
        self.amostras_bloco = int(amostras_bloco)
        self.bloco_s = self.amostras_bloco / self.taxa
        self.lim = float(g["silencio_rms"] if silencio_rms is None else silencio_rms)
        self.n_suav = int(g["suavizacao_blocos"])
        self.n_inicio = int(g["inicio_fala_blocos"])
        self.silencio_s = float(g["silencio_s"] if silencio_s is None else silencio_s)
        self.manter_silencio_s = float(g["manter_silencio_s"])
        self.max_fala_s = float(max_fala_s) if max_fala_s is not None else None
        self.descartar_longa = bool(descartar_longa)
        self.reiniciar()

    def reiniciar(self) -> None:
        # Blocos recentes guardados antes de confirmar a fala, para não cortar o começo.
        self._pre: deque[tuple[np.ndarray, float, float]] = deque(
            maxlen=self.n_suav + self.n_inicio + 5)
        self._mm = MedianaMovel(self.n_suav)
        self.blocos: list[np.ndarray] = []
        self.rms_brutos: list[float] = []
        self.suaves: list[float] = []
        self.blocos_com_som = 0  # blocos até o último bloco suavizado acima do limiar
        self._acima_seguidos = 0
        self.falando = False
        self._aguardando_silencio = False
        self.inicio_fala = 0.0
        self.ultimo_som = 0.0
        self.suave = 0.0
        self.fala_s = 0.0
        self.n_enviados = 0
        self.motivo = "silêncio"

    def _montar_wav(self, t: float, motivo: str) -> bytes:
        self.motivo = motivo
        self.fala_s = max(0.0, self.ultimo_som - self.inicio_fala)
        manter = self.blocos_com_som + math.ceil(self.manter_silencio_s / self.bloco_s)
        enviado = self.blocos[:manter]
        self.n_enviados = len(enviado)
        audio = np.concatenate(enviado)
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(self.taxa)
            w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
        return buf.getvalue()

    def finalizar(self, t: float, motivo: str = "silêncio") -> bytes | None:
        """Encerra a captura atual; devolve WAV se houve fala, ou None."""
        if not self.falando:
            return None
        return self._montar_wav(t, motivo)

    def processar(self, bloco: np.ndarray, t: float, *,
                  rms: float | None = None) -> bytes | None:
        """Processa um bloco em `t` (s). Retorna WAV quando a fala termina."""
        if rms is None:
            _, rms = medir(bloco)
        suave = self._mm.adicionar(rms)
        self.suave = suave

        if self._aguardando_silencio:
            if suave >= self.lim:
                self.ultimo_som = t
            elif t - self.ultimo_som >= self.silencio_s:
                self.reiniciar()
            return None

        if not self.falando:
            self._pre.append((bloco, rms, suave))
            self._acima_seguidos = self._acima_seguidos + 1 if suave >= self.lim else 0
            if self._acima_seguidos >= self.n_inicio:
                self.falando = True
                for b, r, s in self._pre:
                    self.blocos.append(b)
                    self.rms_brutos.append(r)
                    self.suaves.append(s)
                self.blocos_com_som = len(self.blocos)
                self.ultimo_som = self.inicio_fala = t
            return None

        self.blocos.append(bloco)
        self.rms_brutos.append(rms)
        self.suaves.append(suave)
        if suave >= self.lim:
            self.ultimo_som = t
            self.blocos_com_som = len(self.blocos)
            if self.max_fala_s is not None and t - self.inicio_fala >= self.max_fala_s:
                if self.descartar_longa:
                    ultimo = t
                    self.reiniciar()
                    self._aguardando_silencio = True
                    self.ultimo_som = ultimo
                    return None
                return self._montar_wav(t, "limite máximo")
        elif t - self.ultimo_som >= self.silencio_s:
            return self._montar_wav(t, "silêncio")
        return None


def gravar_fala(cfg: dict, mic: Microfone, verboso: bool = False,
                espera_fala_s: float | None = None,
                detector: "DetectorPalmas | None" = None,
                ao_nivel: Callable[[float], None] | None = None,
                medidas: dict | None = None,
                interromper: Callable[[], bool] | None = None) -> "bytes | None | object":
    """Grava na memória até o silêncio. Retorna um WAV (bytes) ou None se ninguém falou.

    Com `detector`, duas palmas antes de a fala começar retornam PALMAS. Com `interromper`,
    conferido a cada bloco só enquanto ninguém fala (não corta a fala no meio): True
    retorna PEDIDO.

    Decisões usam o RMS suavizado (mediana móvel de `suavizacao_blocos`). A fala
    começa após `inicio_fala_blocos` blocos suavizados seguidos acima de
    `silencio_rms`; termina com `silencio_s` contínuos abaixo dele. Com `medidas`, preenche
    silencio_s (espera do silêncio), fala_s, t_parou (time.monotonic() do fim da fala) e motivo.
    """
    g = cfg["gravacao"]
    espera = float(g["espera_fala_s"] if espera_fala_s is None else espera_fala_s)
    cap = CapturaFala(cfg, mic.taxa, mic.amostras_bloco)
    inicio = mic.tempo
    proximo_medidor = 0.0
    wav: bytes | None = None

    while True:
        if interromper is not None and not cap.falando and interromper():
            return PEDIDO
        bloco = mic.ler_bloco()
        t = mic.tempo
        pico, rms = medir(bloco)
        if not cap.falando and detector is not None and detector.processar(pico, t):
            return PALMAS
        wav = cap.processar(bloco, t, rms=rms)
        if ao_nivel is not None:
            ao_nivel(cap.suave)
        if wav is not None:
            break
        if not cap.falando and t - inicio >= espera:
            if verboso:
                print(f"\r  nenhuma fala acima de {cap.lim:.3f} em {espera:.0f} s"
                      f" (último RMS suavizado {cap.suave:.3f})" + " " * 10)
            return None

        if verboso and t >= proximo_medidor:
            print(f"\r  {t - inicio:4.1f}s  rms suav {cap.suave:.3f}  limiar {cap.lim:.3f}  "
                  f"{'FALANDO' if cap.falando else 'esperando'}   ", end="", flush=True)
            proximo_medidor = t + 0.1
        if t - inicio >= g["max_gravacao_s"]:
            wav = cap.finalizar(t, "limite máximo")
            break

    if wav is None:
        # Limite atingido antes de a fala começar (na sessão, a espera pode passar de
        # max_gravacao_s): mesmo resultado de "ninguém falou".
        if verboso:
            print(f"\r  nenhuma fala acima de {cap.lim:.3f} até o limite de gravação" + " " * 10)
        return None

    if medidas is not None:
        # O stream é lido em tempo real, então "agora - silêncio" é quando a fala acabou.
        medidas.update(silencio_s=t - cap.ultimo_som, fala_s=cap.fala_s,
                       t_parou=time.monotonic() - (t - cap.ultimo_som), motivo=cap.motivo)

    if verboso:
        print()
        _resumo_gravacao(cap.suaves, cap.rms_brutos, cap.lim, cap.bloco_s,
                         cap.n_enviados, cap.motivo)
    elif cap.motivo == "limite máximo":
        print("  (limite máximo de gravação atingido)")
    return wav


def salvar_wav_debug(wav: bytes) -> Path:
    """Salva o WAV enviado em debug_audio/AAAAMMDD-HHMMSS-mmm.wav (só com --salvar-audio)."""
    pasta = PASTA / "debug_audio"
    pasta.mkdir(exist_ok=True)
    agora = datetime.now()
    caminho = pasta / f"{agora:%Y%m%d-%H%M%S}-{agora.microsecond // 1000:03d}.wav"
    caminho.write_bytes(wav)
    return caminho


def _resumo_gravacao(suaves: list[float], rms_brutos: list[float], lim: float,
                     bloco_s: float, n_enviados: int, motivo: str) -> None:
    maior = atual = 0
    for s in suaves:
        atual = atual + 1 if s < lim else 0
        maior = max(maior, atual)
    p50, p90 = np.percentile(rms_brutos, [50, 90])
    print(f"  gravado {len(suaves) * bloco_s:.2f}s, enviado {n_enviados * bloco_s:.2f}s "
          f"(parou por {motivo})")
    print(f"  RMS p50 {p50:.3f}  p90 {p90:.3f}  | limiar {lim:.3f}  | "
          f"maior silêncio contínuo {maior * bloco_s:.2f}s")


# ---------------------------------------------------------------------------
# Cliente HTTP (só 127.0.0.1)
# ---------------------------------------------------------------------------

def _url(cfg: dict, caminho: str) -> str:
    return f"http://{HOST}:{cfg['servidor']['porta']}{caminho}"


def _requisitar(req: urllib.request.Request, timeout: float) -> dict:
    try:
        with _HTTP.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        corpo = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {e.code} em {req.full_url}: {corpo}") from None
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise RuntimeError(f"Sem resposta de {req.full_url}: {e}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise RuntimeError(f"Resposta que não é JSON válido de {req.full_url}: {e}") from None


_TRANSCRITOR = None  # TranscritorLocal, carregado em main() quando [stt] backend = "local"
_ROUTINELY = None  # routinely.ClienteRoutinely, criado em main() com [routinely] ativo e o .env
_NUVEM = None  # llm_nuvem.Gemini, criado em main() com [llm_nuvem] ativo e a chave no .env
_SO_NUVEM = False  # --so-nuvem / JARVIS_SO_NUVEM=1: sem GPU e sem cair para o LLM local


def aplicar_so_nuvem(cfg: dict) -> dict:
    """Modo só nuvem: o LLM é só o Gemini (sem reserva local, nada carregado no Ollama) e o
    Whisper roda na CPU com o modelo de [stt] reserva. Devolve uma cópia; o config.toml não muda."""
    st = dict(cfg.get("stt", {}))
    r = st.get("reserva") or {}
    st.update(modelo=r.get("modelo", "small"), device="cpu",
              compute_type=r.get("compute_type", "int8"), reserva=None)
    nuvem = {**cfg.get("llm_nuvem", {}), "ativo": True, "estrategia": "nuvem_primeiro",
             "pre_carregar_local": False}
    return {**cfg, "stt": st, "llm_nuvem": nuvem}


_ULTIMO_LLM = ""  # quem respondeu o último conversar(): "nuvem" ou "local" (só para o -v)


def transcrever(cfg: dict, wav: bytes) -> dict:
    """Whisper local (se carregado) ou a rota /v1/speech/transcribe do servidor."""
    if _TRANSCRITOR is not None:
        return _TRANSCRITOR.transcrever(wav)
    return transcrever_servidor(cfg, wav)


def transcrever_servidor(cfg: dict, wav: bytes) -> dict:
    """POST multipart: campo `file` (obrigatório) e `language` (opcional)."""
    fronteira = uuid.uuid4().hex
    partes = [
        f"--{fronteira}\r\n"
        'Content-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        "Content-Type: audio/wav\r\n\r\n".encode() + wav + b"\r\n"
    ]
    idioma = cfg.get("stt", {}).get("idioma", cfg["servidor"].get("idioma", ""))
    if idioma:
        partes.append(
            f'--{fronteira}\r\nContent-Disposition: form-data; name="language"\r\n\r\n'
            f"{idioma}\r\n".encode()
        )
    corpo = b"".join(partes) + f"--{fronteira}--\r\n".encode()
    req = urllib.request.Request(
        _url(cfg, "/v1/speech/transcribe"), data=corpo, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={fronteira}"},
    )
    return _requisitar(req, cfg["servidor"]["timeout_transcricao_s"])


def conversar(cfg: dict, texto: str, mensagens: list[dict] | None = None,
              ferramentas: list[dict] | None = None, so_local: bool = False,
              motivos: frozenset[str] = frozenset()) -> "str | dict":
    """Sem `mensagens`, envia system_prompt + texto; o modo sessão passa o histórico pronto.

    Com `ferramentas` (formato OpenAI), devolve {"content": ..., "tool_calls": [...]}: o
    OpenJarvis repassa as tools ao modelo e devolve a escolha sem executar nada
    (server/routes.py, caminho com request_body.tools). Sem elas, devolve o texto.
    Com [llm_nuvem] ligado, tenta o Gemini primeiro; se ele falhar, o mesmo pedido vai ao
    LLM local. `so_local` pula a nuvem (pré-carregar o modelo local na GPU)."""
    global _ULTIMO_LLM
    s = cfg["servidor"]
    if mensagens is None:
        mensagens = []
        if s.get("system_prompt", "").strip():
            mensagens.append({"role": "system", "content": s["system_prompt"].strip()})
        mensagens.append({"role": "user", "content": com_data(cfg, texto)})
    payload = {
        "model": s["modelo"],
        "messages": mensagens,
        "max_tokens": s.get("max_tokens", 512),
        "stream": False,
    }
    if ferramentas:
        payload["tools"] = ferramentas
    msg = None
    if not so_local and _NUVEM is not None and _NUVEM.deve_usar(mensagens, ferramentas, motivos):
        try:
            msg, _ULTIMO_LLM = _NUVEM.pedir(payload), "nuvem"
        except llm_nuvem.SemNuvem:
            pass
    resp: object = msg
    if msg is None and _SO_NUVEM and not so_local:
        # Sem a reserva local: o Ollama carregaria o modelo na GPU.
        raise RuntimeError("a nuvem não respondeu e o modo só nuvem desliga o LLM local")
    try:
        if msg is None:
            req = urllib.request.Request(
                _url(cfg, "/v1/chat/completions"), data=json.dumps(payload).encode(),
                method="POST", headers={"Content-Type": "application/json"},
            )
            resp = _requisitar(req, s["timeout_chat_s"])
            msg, _ULTIMO_LLM = resp["choices"][0]["message"], "local"
        if ferramentas:
            return {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or []}
        return msg["content"] or ""
    except (KeyError, IndexError, TypeError, AttributeError):
        raise RuntimeError(f"Resposta inesperada do chat: {str(resp)[:300]}") from None


def testar_servidor(cfg: dict) -> bool:
    ok = True
    for caminho in ("/health", "/v1/speech/health"):
        req = urllib.request.Request(_url(cfg, caminho))
        try:
            print(f"  GET {caminho}: {_requisitar(req, 5)}")
        except RuntimeError as e:
            print(f"  GET {caminho}: FALHOU — {e}")
            ok = False
    return ok


# ---------------------------------------------------------------------------
# Modos
# ---------------------------------------------------------------------------

def responder(cfg: dict, wav: bytes | None, voz: "Voz | None" = None) -> None:
    """Transcreve, conversa e fala. Roda com o microfone já fechado."""
    if wav is None:
        print("  Nada ouvido. Voltando a escutar.")
        return
    t0 = time.monotonic()
    r = transcrever(cfg, wav)
    texto = (r.get("text") or "").strip()
    print(f"  Você ({r.get('language')}, {time.monotonic() - t0:.1f}s): {texto or '(vazio)'}")
    if not texto:
        return
    t0 = time.monotonic()
    resposta = conversar(cfg, texto)
    print(f"\nJarvis ({time.monotonic() - t0:.1f}s):\n{resposta.strip()}\n")
    if voz is not None:
        try:
            with mcp_voz.TRAVA_FALA:
                voz.falar(resposta)  # bloqueia até o fim: o microfone só reabre depois
        except Exception as e:
            print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")


CONFIRMACAO_PERMISSAO = {"allow": "Aprovado, senhor.", "deny": "Negado, senhor.",
                         "ask": "Deixei para confirmar na tela, senhor."}
PERMISSAO_EXPIROU = "O pedido expirou; ficou na tela, senhor."
PENDENTES_DESLIGADO = "A confirmação por voz está desligada, senhor."
MIN_APOS_BIPE_PERMISSAO_S = 0.8  # o eco do "Aprova?" não pode virar resposta


def voz_local(voz):
    """A voz local (Piper) de uma VozComReserva; a própria voz nos outros casos."""
    return getattr(voz, "local", None) or voz


def voz_permissao(voz, pcfg: dict | None):
    """A voz das frases de permissão (pedido, confirmações, "expirou"). Padrão: a local,
    para o comando não ir à nuvem. Com [permissoes] voz_nuvem = true, a voz normal (Fish
    com reserva local): o texto do comando vai ao Fish Audio, por escolha do usuário."""
    return voz if pcfg and pcfg.get("voz_nuvem") is True else voz_local(voz)


def _ouvir_apos_fala(cfg: dict, mic) -> None:
    """Depois de o Jarvis falar: toca o bipe e aceita só o que vier `minimo` s depois dele
    (maior entre eco_s, descartar_apos_bipe_s e MIN_APOS_BIPE_PERMISSAO_S).

    EscutaContinua (sessão): já está muda; bipe e ouvir(agora + mínimo). Microfone cru
    (modo_escuta): o pipe acumulou a própria fala; reabre, descarta o transitório, toca o
    bipe e descarta pelo relógio de amostras (como posicionar_apos_bipe)."""
    g = cfg["gravacao"]
    eco = float(cfg.get("sessao", {}).get("eco_s", 0.4))
    minimo = max(eco, float(g["descartar_apos_bipe_s"]), MIN_APOS_BIPE_PERMISSAO_S)
    if hasattr(mic, "ouvir"):
        tocar_bipe(cfg)
        mic.ouvir(time.monotonic() + minimo)
        return
    abertura = float(g["descartar_abertura_s"])
    mic.fechar()
    mic.abrir()
    mic.descartar(abertura)
    t_stream = mic.tempo
    t0 = time.monotonic()
    tocar_bipe(cfg)
    decorrido = time.monotonic() - t0
    if decorrido > float(g["bipe_max_s"]):  # pipe perto de encher: reabre de novo
        mic.fechar()
        mic.abrir()
        mic.descartar(max(abertura, minimo))
        return
    mic.descartar(max(0.0, t_stream + decorrido + minimo - mic.tempo))


def atender_permissao(cfg: dict, srv: "mcp_voz.ServidorAvisos", mic, voz, pcfg: dict,
                      falar: Callable[[str], "bool | None"], verboso: bool = False, *,
                      antes: Callable[[], None] | None = None,
                      ao_ouvir: Callable[[], None] | None = None) -> str | None:
    """Atende o pedido de permissão pendente por voz: fala a frase, escuta uma janela de
    `janela_escuta` s e responde allow/deny/ask ao servidor.

    `falar` fala sem pegar TRAVA_FALA (quem chama decide a trava). `voz` não é usada aqui
    (a fala vai por `falar`). Na dúvida (silêncio, palmas, filtro, erro no STT/gravação)
    responde "ask", nunca "allow". Retorna a decisão, "expirado" (respondido/timeout no
    servidor enquanto ouvia: avisa só que expirou) ou None sem pedido. O log tem só
    categoria e decisão: nunca a frase (tem o comando) nem o que o senhor disse.

    Com desligar/reiniciar armado, responde "ask" na hora e não fala nada (o "cancela"
    continua livre). `antes` roda só com pedido confirmado (ex.: descartar pendências da
    sessão); `ao_ouvir`, logo antes da janela. Se `falar` levantar ou devolver False na
    frase do pedido, responde "ask" sem abrir a janela."""
    pedido = srv.pedido_pendente()
    if pedido is None:
        return None
    pid = pedido.id
    cat = pedido.categoria

    def expirou() -> bool:
        return srv.expirado(pid)

    def dizer_seguro(texto: str) -> bool:
        try:
            return falar(texto) is not False
        except Exception as e:  # nunca o texto: a frase tem o comando
            print(f"  ⚠ permissão: voz falhou ({type(e).__name__})")
            return False

    if pc.desligamento_pendente() is not None:
        srv.responder(pid, "ask")
        print(f"  🔐 permissão {cat}: ask (desligamento armado)")
        return "ask"
    if antes is not None:
        antes()
    silenciar = getattr(mic, "silenciar", None)
    if silenciar is not None:
        silenciar()
    if not dizer_seguro(pedido.frase):
        if not srv.responder(pid, "ask"):
            print(f"  🔐 permissão {cat}: expirado")
            return "expirado"
        print(f"  🔐 permissão {cat}: ask (voz falhou)")
        return "ask"
    decisao = "ask"
    if not expirou():
        try:
            if ao_ouvir is not None:
                ao_ouvir()
            _ouvir_apos_fala(cfg, mic)
            wav = gravar_fala(cfg, mic, verboso, espera_fala_s=float(pcfg["janela_escuta"]),
                              interromper=expirou)
            if silenciar is not None:
                silenciar()
            if isinstance(wav, bytes) and not expirou():
                r = transcrever(cfg, wav)
                if not FiltroTranscricao(cfg).avaliar(r):
                    decisao = permissoes.decisao(
                        r.get("text") or "", r.get("logprob"), aprovavel=pedido.aprovavel,
                        logprob_min=pcfg["logprob_min"], frases_aprovar=pcfg["frases_aprovar"])
        except Exception as e:  # microfone/STT: na dúvida, a tela decide
            print(f"  ⚠ permissão: falha ao ouvir ({type(e).__name__}); fica para a tela")
            decisao = "ask"
        finally:
            if silenciar is not None:
                silenciar()
    if expirou() or not srv.responder(pid, decisao):
        print(f"  🔐 permissão {cat}: expirado")
        dizer_seguro(PERMISSAO_EXPIROU)
        return "expirado"
    print(f"  🔐 permissão {cat}: {decisao}")
    dizer_seguro(CONFIRMACAO_PERMISSAO.get(decisao, CONFIRMACAO_PERMISSAO["ask"]))
    return decisao


def executar_sessao(cfg: dict, voz: "Voz | None", tela: "Tela | None",
                    verboso: bool = False, salvar_audio: bool = False,
                    pedido_inicial: str | None = None,
                    repo_lembretes: "lembretes.RepositorioLembretes | None" = None,
                    lembretes_disparador_ativo: bool = True,
                    avisos: "mcp_voz.ServidorAvisos | None" = None,
                    pcfg: dict | None = None) -> bool:
    """Sessão aberta por duas palmas ou despertar por voz: conversa até encerrar.

    Com `avisos` e `pcfg` (permissoes.ler_config) ativo, um pedido de permissão que
    chegue é atendido entre os turnos: a próxima fala do senhor é a resposta.

    Encerra com uma frase de [sessao] frases_encerrar, duas palmas enquanto ouve,
    ou `inatividade_s` sem fala aceita. O microfone fica aberto a sessão inteira
    (EscutaContinua); o que ele capta durante STT, LLM, fala do Jarvis e `eco_s`
    depois dela é descartado.

    Com `pedido_inicial` não vazio (ex.: "Jarvis, que horas são?"), pula saudação
    e resumo do dia e processa esse texto como 1º turno. Devolve True se o senhor
    pediu para desarmar o despertar por voz (voltar ao modo só palmas).
    """
    s = cfg["sessao"]
    inatividade = float(s.get("inatividade_s", 20))
    aviso_fim = s.get("aviso_encerramento", "Encerrando a sessão, senhor.")
    filtro = FiltroTranscricao(cfg)
    ultima_fala = [""]  # para o "pode repetir?"
    ultima_privada = [False]
    comandos = carregar_comandos(cfg)
    pesquisa = bool(cfg.get("pesquisa", {}).get("ativo", False))
    tempo_ativo = bool(cfg.get("tempo", {}).get("ativo", False))
    lemb_local = repo_lembretes is None
    repo_lemb = repo_lembretes if repo_lembretes is not None else lembretes.abrir(cfg, PASTA)
    # Ferramentas de lembrete só com o repositório e o disparador (sem ele o lembrete nunca avisa).
    repo_ferr = repo_lemb if lembretes_disparador_ativo else None
    tools = ferramentas.definicoes(cfg, repo_ferr) if ferramentas.ativas(cfg) else None
    # Com ferramentas, o prompt é o de [ferramentas] (o de [servidor] manda falar "abre ...").
    prompt_base = (cfg["ferramentas"].get("system_prompt") if tools else None) or \
        cfg["servidor"].get("system_prompt", "")
    fatos = memoria_fatos.carregar(cfg, PASTA)
    try:
        indice_rag = rag_fts.carregar(cfg, PASTA, indexar=False)  # a thread de main() indexa
    except (OSError, sqlite3.Error) as e:
        print(f"  ⚠ RAG ignorado: {e}")
        indice_rag = None
    max_trechos_rag = int(cfg.get("rag", {}).get("max_trechos", 4))
    max_chars_rag = int(cfg.get("rag", {}).get("max_chars", 1600))
    min_cobertura_rag = float(cfg.get("rag", {}).get("min_cobertura", 0.5))
    turnos_rag = int(cfg.get("rag", {}).get("turnos_continuacao", 2))
    max_fatos_prompt = int(cfg.get("memoria", {}).get("max_no_prompt", 30))
    confirmar_memoria = bool(cfg.get("memoria", {}).get("confirmar", True))
    confirmacao = memoria_fatos.Confirmacao()
    fechar_pendente: list[tuple[str, str, str, tuple[int, ...]] | None] = [None]  # (tipo, alvo, rotulo, tab_ids)
    _verbos_fechar = frozenset({"fechar", "fecha", "feche"})
    cancelar_lembretes_pendente: list[bool] = [False]
    cfg_pc = cfg.get("pc") if isinstance(cfg.get("pc"), dict) else {}
    pc_ativo = pc.ativo(cfg)  # a mesma checagem de ferramentas.py
    energia_pendente: list[str | None] = [None]  # "desligar"/"reiniciar" esperando o "sim"

    def limpar_pendencias() -> None:
        """Zera toda pergunta pendurada (memória, fechar, desligar, lembretes)."""
        if confirmacao.cancelar():
            print("  turno: memoria pendente descartada")
        if fechar_pendente[0] is not None:
            fechar_pendente[0] = None
            print("  turno: fechar pendente descartado")
        if energia_pendente[0] is not None:
            energia_pendente[0] = None
            print("  turno: pc pendente descartado")
        if cancelar_lembretes_pendente[0]:
            cancelar_lembretes_pendente[0] = False
            print("  turno: cancelar lembretes descartado")

    def cancelar_armado() -> bool:
        """Com desligar/reiniciar armado: desarma, zera as outras pendências e avisa."""
        acao_armada = pc.desligamento_pendente()
        if acao_armada is None or not pc.cancelar_desligamento():
            return False
        print("  turno: pc desligamento cancelado")
        limpar_pendencias()
        dizer(pc.CANCELADO_ENERGIA[acao_armada])
        ultimo[0] = time.monotonic()
        return True

    def fim_com_energia(aviso: str) -> str:
        # O timer armado NÃO é cancelado ao fim da sessão (silêncio ou "tchau"): o senhor
        # confirmou e ouviu o prazo. Só avisa; palmas, "cancela" ou "para" ainda desarmam.
        acao_armada = pc.desligamento_pendente()
        return f"{aviso} {pc.CONTINUA_ENERGIA[acao_armada]}" if acao_armada else aviso

    def pedir_energia(acao: str, fala: str) -> str:
        """`pedir_confirmacao` da ferramenta energia: só guarda a pendência e devolve a
        pergunta, como o parser; o agendamento continua só em resolver_energia (o "sim").
        `fala` é o que o senhor disse neste turno (a parte enviada ao LLM)."""
        armada = pc.desligamento_pendente()
        if armada is not None:  # já armado: o LLM não troca nem reagenda
            print("  turno: pc pedido do LLM ignorado (já armado)")
            return f"{pc.CONTINUA_ENERGIA[armada]} Diga cancelar para desarmar."
        if energia_pendente[0] is not None:  # o parser já perguntou nesta fala
            return ""
        if not pc.pede_energia(fala):  # o LLM pediu sem o senhor pedir: não pergunta
            print("  turno: pc pedido do LLM recusado (fala sem desligar/reiniciar o PC)")
            return ferramentas.NAO_CONSIGO
        if (fechar_pendente[0] is not None or cancelar_lembretes_pendente[0]
                or confirmacao.pendente is not None):  # uma pendência por vez
            print("  turno: pc pendente descartado (outra pergunta na mesma fala)")
            return PC_UM_DE_CADA_VEZ
        energia_pendente[0] = acao
        return pc.PERGUNTAS_ENERGIA[acao]

    def resolver_energia(texto: str) -> tuple[str, str, str | None] | None:
        """(categoria, fala, ação a agendar ou None). Só "sim"/verbo da ação confirmam;
        "não" cancela; outro assunto, ruído ou silêncio (None) também NÃO executa."""
        if energia_pendente[0] is None:
            return None
        acao_e = energia_pendente[0]
        energia_pendente[0] = None
        decisao = pc.confirmacao_energia(texto, acao_e)
        if decisao is True:
            return f"pc {acao_e} confirmado", pc.aviso_desligamento(acao_e, cfg_pc), acao_e
        if decisao is False:
            return f"pc {acao_e} cancelado", f"Certo, não vou {acao_e}, senhor.", None
        print(f"  turno: pc {acao_e} descartado")  # segue o fluxo normal com esse texto
        return None

    def resolver_cancelar_lembretes(texto: str) -> tuple[str, str] | None:
        if not cancelar_lembretes_pendente[0]:
            return None
        cancelar_lembretes_pendente[0] = False
        decisao = lembretes.resposta_confirmacao_cancelar(texto)
        if decisao is True and repo_lemb is not None:
            return "lembrete cancelar confirmado", lembretes.formatar_cancelamento(repo_lemb.cancelar_todos())
        if decisao is False:
            return "lembrete cancelar cancelado", "Certo, mantive seus lembretes, senhor."
        return None

    def resolver_fechar(texto: str) -> tuple[str, str] | None:
        if fechar_pendente[0] is None:
            return None
        tipo_f, nome_f, rotulo_f, ids_f = fechar_pendente[0]
        fechar_pendente[0] = None
        decisao = memoria_fatos.resposta_confirmacao(texto, verbos=_verbos_fechar)
        if decisao is True:
            if tipo_f == "aba":
                ponte = midia.ponte_ativa()
                if ponte is not None and ponte.fechar_abas_ids(ids_f):
                    return f"fechar aba {nome_f} confirmado", f"Fechando {rotulo_f}, senhor."
                return f"fechar aba {nome_f} falhou", f"Não consegui fechar {rotulo_f}, senhor."
            if fechar_escopos(nome_f):
                return f"fechar {nome_f} confirmado", f"Fechando {rotulo_f}, senhor."
            return f"fechar {nome_f} falhou", f"Não consegui fechar {rotulo_f}, senhor."
        if decisao is False:
            cat = f"fechar aba {nome_f} cancelado" if tipo_f == "aba" else f"fechar {nome_f} cancelado"
            return cat, "Certo, não fechei, senhor."
        return None
    turnos_agenda = int(cfg.get("llm_nuvem", {}).get("turnos_agenda", 2))
    turno_n = [0]            # turnos processados nesta sessão
    agenda_no_turno = [-99]  # último turno que pôs a agenda no histórico
    ultimo_rag: list = ["", -99]  # [bloco_rag, turno_n] para perguntas de acompanhamento

    def _prompt_atual() -> str:
        bloco = fatos.bloco_prompt(max_fatos_prompt) if fatos is not None else ""
        base = prompt_base.strip()
        return f"{base}\n\n{bloco}" if bloco else base

    memoria = Memoria(_prompt_atual(), int(s.get("max_trocas", 10)))
    try:  # relida a cada sessão: editar o agenda.toml não exige reiniciar o serviço
        aulas = agenda.carregar_agenda(PASTA / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
    except (ValueError, OSError) as e:  # tomllib.TOMLDecodeError é ValueError
        print(f"  ⚠ agenda ignorada: {e}")
        aulas = None
    det = DetectorPalmas(cfg)
    lim = float(cfg["gravacao"]["silencio_rms"])
    nivel_mic = nivel_voz = None
    if tela is not None:
        def nivel_mic(rms: float) -> None:
            # 0 abaixo de metade do limiar de silêncio; 1 em ~3,5x o limiar.
            tela.nivel("mic", (rms - 0.5 * lim) / (3 * lim))

        def nivel_voz(valor: float) -> None:
            tela.nivel("voz", valor)

    fim_fala = [time.monotonic()]  # quando o Jarvis parou de falar (para a medida ouvir_s)
    it = cfg.get("interrupcao", {})
    interromper = bool(it.get("ativo", True))
    pre_fala_s = float(it.get("pre_fala_s", 0.6))
    interrupcao: list[str | None] = [None]  # "palmas"/"voz" da última fala ou espera do LLM

    def novo_interruptor() -> Interruptor:
        modo = it.get("voz", "fone")
        com_voz = modo == "sempre" or (modo == "fone" and fone_conectado() is True)
        return Interruptor(cfg, com_voz, mic.taxa, mic.amostras_bloco)

    def avisar_interrupcao(motivo: str, quando: str) -> None:
        print(f"  ✋ interrompido ({motivo}, {quando})")
        if tela is not None:
            tela.estado("ouvindo")

    def dizer(texto: str, interrompivel: bool = True, privado: bool = False,
              permissao: bool = False) -> bool:
        """Fala (e mostra) `texto`. False só se a voz falhou. `permissao`: frase de
        permissão, pela voz de voz_permissao (local, ou a normal com voz_nuvem)."""
        ok = True
        if texto != NAO_ENTENDI:  # "repete" depois do "não entendi" repete a resposta de antes
            ultima_fala[0] = texto
            ultima_privada[0] = privado
        print(f"\nJarvis: {'(resposta privada; fora do log)' if privado else texto}\n")
        if tela is not None:
            tela.mensagem("jarvis", texto)
            tela.estado("falando")
        if voz is not None:
            with mcp_voz.TRAVA_FALA:  # espera um aviso em curso, antes de armar a vigia
                vigia = novo_interruptor() if interrompivel and interromper else None
                if vigia is not None:
                    mic.vigiar(vigia, pre_fala_s)
                try:
                    (voz_permissao(voz, pcfg) if permissao else voz).falar(
                        texto, ao_nivel=nivel_voz,  # bloqueia; a escuta só vigia
                        parar=mic.interrompido if vigia is not None else None)
                except Exception as e:
                    ok = False
                    print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")
                if vigia is not None:
                    motivo = mic.parar_vigia()
                    if verboso:
                        print(f"  (vigia: RMS máx {vigia.rms_max:.3f}, limiar "
                              f"{vigia.limiar:.3f}, voz {'sim' if vigia.voz else 'não'})")
                    if motivo:
                        interrupcao[0] = motivo
                        avisar_interrupcao(motivo, "falando")
        fim_fala[0] = time.monotonic()
        return ok

    def pensar(funcao: Callable[[], str]) -> str | None:
        """Roda `funcao` (o LLM) vigiando o microfone; None se o senhor interromper (a
        resposta que chegar depois é descartada)."""
        if not interromper:
            return funcao()
        mic.vigiar(novo_interruptor(), pre_fala_s)
        caixa: dict = {}
        pronto = threading.Event()

        def rodar() -> None:
            try:
                caixa["r"] = funcao()
            except BaseException as e:  # repassado na thread da sessão
                caixa["e"] = e
            finally:
                pronto.set()

        threading.Thread(target=rodar, name="llm", daemon=True).start()
        while not pronto.wait(0.01) and not mic.interrompido.is_set():
            pass
        motivo = mic.parar_vigia()
        if motivo and not pronto.is_set():
            interrupcao[0] = motivo
            avisar_interrupcao(motivo, "pensando")
            return None
        # resposta pronta: vale ela (uma fala que começou junto é pega pela vigia da fala)
        mic.silenciar()
        if "e" in caixa:
            raise caixa["e"]
        return caixa["r"]

    def resumo_do_dia() -> None:
        """Primeira sessão do dia: o que falta hoje (Routinely + aulas). Só marca o dia
        como resumido se o Routinely respondeu; senão tenta de novo na próxima sessão."""
        r = cfg.get("routinely", {})
        if _ROUTINELY is None or not r.get("resumo_primeira_sessao", True):
            return
        agora = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
        if routinely.ja_resumiu(agora.date()):
            return
        dados = _ROUTINELY.obter(agora.date(), float(r.get("espera_s", 8)))
        if dados is None:
            print("  (resumo do dia adiado: Routinely sem resposta)")
            return
        print("  turno: resumo do dia")  # categoria; a rotina não vai para o log
        fala = routinely.resumo(dados, aulas, agora.date(), "Hoje",
                                a_partir_de=routinely.agora_minutos(agora))
        clima, lembs = extras_briefing(agora)
        dizer(briefing.montar([fala, clima, lembs]), privado=lembs is not None)  # lembrete fora do log
        memoria.registrar("O que eu tenho hoje?", briefing.montar(
            [fala + " " + routinely.lista_completa(dados, aulas, agora.date()), clima]))
        agenda_no_turno[0] = turno_n[0]
        routinely.marcar_resumo(agora.date())

    def extras_briefing(agora) -> tuple[str | None, str | None]:
        """(tempo de hoje, lembretes de hoje) para o briefing; None no que estiver
        desligado ou fora do ar."""
        b = cfg.get("briefing", {})
        clima = None
        if tempo_ativo and b.get("tempo", True):
            clima = tempo.atender(cfg, "hoje")
            if clima == tempo.ERRO_FALADO:
                clima = None
        lembs = None
        if repo_lemb is not None and b.get("lembretes", True):
            try:
                itens = repo_lemb.listar_pendentes()
            except (RuntimeError, OSError, sqlite3.Error) as e:
                print(f"  ⚠ briefing: lembretes falharam: {type(e).__name__}")
                itens = []
            lembs = briefing.lembretes_hoje([(i.quando, i.texto) for i in itens], agora)
        return clima, lembs

    def acao_memoria(acao: str, conteudo: str) -> tuple[str, str, bool]:
        """Pedido de memória já reconhecido; mesmo retorno de acao_local."""
        categoria, fala, mudou = memoria_fatos.despachar(acao, conteudo, fatos, confirmacao,
                                                         confirmar_memoria)
        if mudou:
            memoria.system = _prompt_atual()
        return categoria, fala, False

    def abrir_comando(cmd_alvo) -> None:
        url_alvo = url_comando(cmd_alvo)
        ponte = midia.ponte_ativa()
        if url_alvo is not None and ponte is not None:
            rot_alvo = "a pesquisa" if cmd_alvo.nome == "pesquisa" else rotulo_comando(cmd_alvo)
            try:
                if ponte.abrir_url(url_alvo, chave=cmd_alvo.nome, rotulo=rot_alvo):
                    return
            except ValueError:
                pass
        executar_comando(cmd_alvo)

    def acao_local(parte: str) -> tuple[str, str, bool | str] | None:
        """Executa uma parte da fala sem o LLM, se for ação local, e devolve (categoria
        para o log, resposta falada, guardar na memória: True guarda a resposta, um texto
        guarda esse texto no lugar dela); senão None. Mesma ordem de
        antes: comando, pesquisa, conta, hora (se não for agenda), agenda."""
        pedido_mem = memoria_fatos.intencao(parte) if fatos is not None else None
        if pedido_mem is not None and pedido_mem[0] != "listar":
            return acao_memoria(*pedido_mem)  # antes de tudo: o resto da frase é o fato
        cmd = achar_comando(comandos, parte)  # comandos fixos ANTES do LLM
        if cmd is not None:
            try:
                abrir_comando(cmd)
                return f"comando {cmd.nome}", cmd.resposta, False  # nome da tabela, não a fala
            except (RuntimeError, OSError, ValueError) as e:
                print(f"  ⚠ comando {cmd.nome} falhou: {e}")
                return f"comando {cmd.nome}", "Não consegui executar esse comando, senhor.", False
        cmd_fechar = pedido_fechar(comandos, parte)
        if cmd_fechar is not None:
            rotulo = rotulo_comando(cmd_fechar)
            if url_comando(cmd_fechar) is not None:
                ponte = midia.ponte_ativa()
                if ponte is None or not ponte.conectada():
                    return (f"fechar aba {cmd_fechar.nome} sem_extensao",
                            "A extensão do Chrome não está conectada para fechar abas, senhor.", False)
                ativos_aba = ponte.abas_ativas(cmd_fechar.nome)
                if not ativos_aba:
                    return (f"fechar aba {cmd_fechar.nome} inativo",
                            f"Não fui eu que abri {rotulo}, ou a aba já foi fechada, senhor.", False)
                ids_pin = tuple(tid for tid, _ in ativos_aba)
                fechar_pendente[0] = ("aba", cmd_fechar.nome, rotulo, ids_pin)
                return (f"fechar aba {cmd_fechar.nome} pendente",
                        f"Fecho {rotulo} no Chrome, senhor?", False)
            if not cmd_fechar.fechar:
                return f"fechar {cmd_fechar.nome} recusado", "Esse eu não fecho por voz, senhor.", False
            if not em_servico():
                return f"fechar {cmd_fechar.nome} fora_servico", "Só consigo fechar rodando como serviço, senhor.", False
            if not escopos_ativos(cmd_fechar.nome):
                return (f"fechar {cmd_fechar.nome} inativo",
                        f"Não fui eu que abri {rotulo}, ou ele já foi fechado, senhor.", False)
            fechar_pendente[0] = ("escopo", cmd_fechar.nome, rotulo, ())
            sufixo = "inteira" if rotulo.lower().startswith("a ") else "inteiro"
            return (f"fechar {cmd_fechar.nome} pendente",
                    f"Isso fecha {rotulo} {sufixo}, inclusive outras janelas. Confirma, senhor?", False)
        aba_gen = pedido_fechar_aba(parte)
        if aba_gen is not None:
            chave_aba, rotulo_aba = aba_gen
            ponte = midia.ponte_ativa()
            if ponte is None or not ponte.conectada():
                return (f"fechar aba {chave_aba} sem_extensao",
                        "A extensão do Chrome não está conectada para fechar abas, senhor.", False)
            ativos_aba = ponte.abas_ativas(chave_aba)
            if not ativos_aba:
                msg_inativo = (
                    "Não há nenhuma aba aberta por mim no Chrome, senhor."
                    if chave_aba in ("_ultima", "_todas")
                    else f"Não fui eu que abri {rotulo_aba}, ou a aba já foi fechada, senhor."
                )
                return f"fechar aba {chave_aba} inativo", msg_inativo, False
            ids_pin = tuple(tid for tid, _ in ativos_aba)
            if chave_aba == "_ultima" or (chave_aba == "_todas" and len(ativos_aba) == 1):
                rotulo_exib = ativos_aba[0][1]
            elif chave_aba == "_todas":
                rotulo_exib = f"as {len(ativos_aba)} abas que eu abri"
            else:
                rotulo_exib = rotulo_aba
            fechar_pendente[0] = ("aba", chave_aba, rotulo_exib, ids_pin)
            return (f"fechar aba {chave_aba} pendente",
                    f"Fecho {rotulo_exib} no Chrome, senhor?", False)
        consulta = acoes.consulta_pesquisa(parte) if pesquisa else None
        if consulta is not None:
            try:
                cmd_p = acoes.comando_pesquisa(cfg, consulta)
                abrir_comando(cmd_p)
                resposta = cmd_p.resposta
            except (RuntimeError, OSError, ValueError) as e:
                print(f"  ⚠ pesquisa falhou: {e}")
                resposta = "Não consegui abrir a pesquisa, senhor."
            # Fora da memória, como os comandos: com "Pesquisando X" no histórico, o LLM
            # passava a responder "Pesquisando..." sem abrir nada.
            return "pesquisa", resposta, False
        resultado_conta = acoes.conta(parte)
        if resultado_conta is not None:
            return "conta", resultado_conta, True
        acao_midia = midia.intencao(parte)
        if acao_midia is not None:
            return f"midia {acao_midia}", midia.executar(acao_midia), False
        vol_midia = midia.pedido_volume(parte)
        if vol_midia is not None:
            return f"midia volume {vol_midia[0]}", midia.executar_volume(*vol_midia), False
        musica = midia.pedido_tocar(parte)
        if musica is not None:
            return "midia tocar", midia.tocar_musica(cfg, musica, executar_comando), False
        acao_pc = pc.intencao(parte) if pc_ativo else None  # frase inteira: não pega "desliga a música"
        if acao_pc in ("desligar", "reiniciar"):
            energia_pendente[0] = acao_pc  # nunca executa direto: pergunta e espera o "sim"
            return f"pc {acao_pc} pendente", pc.PERGUNTAS_ENERGIA[acao_pc], False
        if acao_pc is not None:
            return f"pc {acao_pc}", pc.executar(acao_pc, cfg_pc), False
        if repo_lemb is not None:
            fuso_l = cfg["servidor"].get("fuso") or "America/Manaus"
            acao_l = lembretes.intencao_gerenciar(parte)
            if acao_l == "listar":
                agora_l = agora_no_fuso(fuso_l)
                return "lembrete listar", lembretes.formatar_lista(repo_lemb.listar_pendentes(), agora_l), False
            if acao_l in ("cancelar_um", "cancelar_timer"):
                removido = repo_lemb.cancelar_ultimo(preferir_timer=(acao_l == "cancelar_timer"))
                if removido is None:
                    return "lembrete cancelar", lembretes.formatar_cancelamento(0), False
                msg_c = "Timer cancelado, senhor." if removido.tipo == "timer" else "Lembrete cancelado, senhor."
                return "lembrete cancelar", msg_c, False
            if acao_l == "cancelar_todos":
                pendentes = repo_lemb.listar_pendentes()
                if len(pendentes) <= 1:
                    return "lembrete cancelar", lembretes.formatar_cancelamento(repo_lemb.cancelar_todos()), False
                cancelar_lembretes_pendente[0] = True
                return (
                    "lembrete cancelar pendente",
                    f"Você tem {len(pendentes)} lembretes pendentes. Cancela todos, senhor?",
                    False,
                )
            agora_l = agora_no_fuso(fuso_l)
            novo_l = lembretes.intencao_detalhada(parte, agora_l)
            if novo_l is not None:
                if not lembretes_disparador_ativo:
                    return "lembrete indisponivel", "Não consigo disparar lembretes sem voz ativa, senhor.", False
                quando_l, texto_l, tipo_l = novo_l
                try:
                    repo_lemb.adicionar(quando_l, texto_l, tipo=tipo_l)
                    return "lembrete criar", lembretes.formatar_confirmacao(quando_l, agora_l), False
                except lembretes.LimiteLembretesError:
                    return "lembrete criar", "Você já atingiu o limite de lembretes pendentes, senhor.", False
                except (RuntimeError, OSError, sqlite3.Error) as e:
                    print(f"  ⚠ lembrete falhou: {e}")
                    return "lembrete criar", "Não consegui salvar esse lembrete, senhor.", False
        if pedido_mem is not None:  # "listar": depois de comando, pesquisa e conta
            return acao_memoria(*pedido_mem)
        cidade_tempo = str(cfg.get("tempo", {}).get("cidade", "Manaus"))
        pergunta_tempo = tempo.intencao(parte, cidade=cidade_tempo) if tempo_ativo else None
        if pergunta_tempo is not None:
            return "tempo", tempo.atender(cfg, pergunta_tempo), True
        if briefing.intencao(parte):
            # "Bom dia, Jarvis" / "resumo do dia": rotina + tempo + lembretes de hoje, a
            # qualquer hora. A memória (vai ao LLM) leva rotina e tempo, nunca os lembretes.
            agora_b = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
            rotina = completa = None
            if _ROUTINELY is not None:
                dados_b = _ROUTINELY.obter(agora_b.date(), float(cfg["routinely"].get("espera_s", 8)))
                if dados_b is not None:
                    rotina = routinely.resumo(dados_b, aulas, agora_b.date(), "Hoje",
                                              a_partir_de=routinely.agora_minutos(agora_b))
                    completa = rotina + " " + routinely.lista_completa(dados_b, aulas, agora_b.date())
                    routinely.marcar_resumo(agora_b.date())  # não repete na próxima sessão
            clima, lembs = extras_briefing(agora_b)
            guardar = briefing.montar([completa, clima]) if (completa or clima) else False
            return "briefing", briefing.montar([rotina, clima, lembs]), guardar
        pergunta_agenda = agenda.intencao(parte)
        fuso = cfg["servidor"].get("fuso") or "America/Manaus"
        if pergunta_agenda is None and agenda.pergunta_hora(parte):
            return "hora", agenda.responder_hora(agora_no_fuso(fuso)), False
        if pergunta_agenda is not None:
            agora = agora_no_fuso(fuso)
            if _ROUTINELY is not None and pergunta_agenda in ("hoje", "amanha"):
                # Rotina do Routinely + aulas do agenda.toml numa linha do tempo; se a API
                # não responder a tempo, cai nas aulas do agenda.toml.
                dia = agora.date() if pergunta_agenda == "hoje" else routinely.amanha(agora.date())
                dados = _ROUTINELY.obter(dia, float(cfg["routinely"].get("espera_s", 8)))
                if dados is not None:
                    rotulo = "Hoje" if pergunta_agenda == "hoje" else "Amanhã"
                    # "à noite", "a partir das 4 da tarde": só esse pedaço do dia.
                    janela = agenda.periodo(parte, routinely.agora_minutos(agora))
                    fala = routinely.resumo(dados, aulas, dia, rotulo, janela=janela)
                    # A memória leva a agenda inteira: sem ela o LLM inventava o
                    # "mais um compromisso" que a fala não detalhou.
                    return ("agenda", fala,
                            fala + " " + routinely.lista_completa(dados, aulas, dia, rotulo))
            if aulas is None:
                return "agenda", ("Não encontrei a agenda, senhor. Crie o agenda.toml a partir "
                                  "do agenda.exemplo.toml."), True
            return "agenda", agenda.responder(pergunta_agenda, aulas, agora), True
        return None

    if tela is not None:
        tela.limpar()
        tela.estado("falando")
        if cfg.get("tela", {}).get("abrir_janela", True):
            tela.abrir_janela()
    print("🟢 Sessão aberta: encerre com 'encerrar', duas palmas ou silêncio.")
    motivo = ["interrompida"]
    desarmou = [False]
    ultimo = [time.monotonic()]
    cpu_ini: float | None = None  # CPU do Chrome medida a partir da 1ª escuta (sem a abertura)
    t_janela = 0.0
    g = cfg["gravacao"]
    eco = float(s.get("eco_s", 0.4))

    def fala_privada(texto: str) -> str | None:
        """Retorna rótulo mascarado se a fala (ou alguma parte composta) contém memória ou lembrete."""
        fuso_p = cfg["servidor"].get("fuso") or "America/Manaus"
        agora_p = agora_no_fuso(fuso_p)
        candidatos = [texto]
        partes_div = acoes.dividir_pedidos(texto)
        if len(partes_div) > 1:
            candidatos.extend(partes_div)
        for p in candidatos:
            if fatos is not None and memoria_fatos.intencao(p) is not None:
                return "(pedido de memória; fora do log)"
            if repo_lemb is not None and (
                lembretes.intencao(p, agora_p) is not None or lembretes.parece_lembrete(p)
                or lembretes.menciona_lembrete(p)
            ):
                return "(pedido de lembrete; fora do log)"
        return None

    def processar_texto(texto: str, medidas: dict) -> bool:
        """Processa um turno já transcrito e filtrado. Retorna True para encerrar a sessão."""
        fuso_p = cfg["servidor"].get("fuso") or "America/Manaus"
        mascara = fala_privada(texto)
        print(f"  Você: {mascara if mascara is not None else texto}")
        if tela is not None:
            tela.mensagem("voce", texto)
        # Desligamento armado: "cancela"/"para"/"pode parar" desarmam ANTES de tudo (até do
        # encerramento e do eh_parar) e zeram as outras pendências.
        if pc.desligamento_pendente() is not None and pc.eh_cancelar_desligamento(texto):
            medidas["sem_llm"] = "pc"
            medidas["t_resposta"] = time.monotonic()
            if cancelar_armado():
                if verboso:
                    mostrar_turno(medidas, voz)
                return False
        if eh_encerramento(cfg, texto):
            print("  turno: encerra")
            motivo[0] = "pedido"
            dizer(fim_com_energia(s.get("despedida", "Até logo, senhor.")), interrompivel=False)
            return True
        if eh_desarmar(cfg, texto):
            print("  turno: desarmar")
            desarmou[0] = True
            medidas["sem_llm"] = "desarmar"
            medidas["t_resposta"] = time.monotonic()
            dizer("Certo, senhor, só palmas.")
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if eh_parar(texto):
            print("  turno: parar")  # "para", "chega", "espera": só volta a ouvir
            limpar_pendencias()
            ultimo[0] = time.monotonic()
            return False
        if eh_repetir(texto):
            print("  turno: repetir")
            ultimo[0] = time.monotonic()
            dizer(ultima_fala[0] or "Ainda não disse nada, senhor.", privado=ultima_privada[0])
            return False
        status = acoes.pergunta_status(texto)
        if status == "uso":  # C7: números do statusLine do Claude Code, sem LLM
            print("  turno: uso")
            medidas["sem_llm"] = "uso"
            medidas["t_resposta"] = time.monotonic()
            dizer(uso_claude.frase_uso(uso_claude.ler_uso(uso_claude.caminho_padrao()),
                                       agora_no_fuso(fuso_p)))
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if status == "pendentes":  # C6
            print("  turno: pendentes")
            medidas["sem_llm"] = "pendentes"
            medidas["t_resposta"] = time.monotonic()
            if not perm_ativa:
                dizer(PENDENTES_DESLIGADO)
            elif avisos.pedido_pendente() is not None:
                atender_pedido()  # repete a frase e escuta: mesmas regras de atender_permissao
            else:
                dizer(avisos.frase_pendentes())  # só contagens e agentes, nunca o comando
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_e = resolver_energia(texto)
        if resolvido_e is not None:
            categoria_e, fala_e, agendar_e = resolvido_e
            print(f"  turno: {categoria_e}")
            medidas["sem_llm"] = "pc"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_e)
            if agendar_e is not None:  # o prazo conta depois do aviso falado
                pc.agendar_desligamento(agendar_e, cfg_pc)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_f = resolver_fechar(texto)
        if resolvido_f is not None:
            categoria_f, fala_f = resolvido_f
            print(f"  turno: {categoria_f}")
            medidas["sem_llm"] = "fechar"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_f)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        resolvido_l = resolver_cancelar_lembretes(texto)
        if resolvido_l is not None:
            categoria_l, fala_l = resolvido_l
            print(f"  turno: {categoria_l}")
            medidas["sem_llm"] = "lembrete"
            medidas["t_resposta"] = time.monotonic()
            dizer(fala_l)
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo[0] = time.monotonic()
            return False
        if fatos is not None:
            resolvido = confirmacao.resolver(texto, fatos)
            if resolvido is not None:
                categoria_m, fala_m, mudou = resolvido
                if mudou:
                    memoria.system = _prompt_atual()
                print(f"  turno: {categoria_m}")  # categoria, nunca o fato
                medidas["sem_llm"] = "memoria"
                medidas["t_resposta"] = time.monotonic()
                dizer(fala_m)
                if verboso:
                    mostrar_turno(medidas, voz)
                ultimo[0] = time.monotonic()
                return False
        turno_n[0] += 1
        # Uma fala pode ter vários pedidos ("pesquisa X e abre o GitHub"): cada parte vai
        # ao despacho local; as que não forem ações locais seguem juntas para o LLM.
        if ((fatos is not None and memoria_fatos.ocupa_fala_inteira(texto))
                or (repo_lemb is not None and lembretes.ocupa_fala_inteira(texto, agora_no_fuso(fuso_p)))):
            partes = [texto]
        else:
            partes = [p for parte in acoes.dividir_pedidos(texto)
                      for p in expandir_abrir(comandos, parte)]
        if len(partes) > 1:
            print(f"  ({len(partes)} pedidos na mesma fala)")
        respostas: list[str] = []
        resto: list[str] = []
        categorias: list[str] = []
        privada = False
        i_energia: int | None = None  # índice da pergunta de desligar em `respostas`
        for parte in partes:
            feito = acao_local(parte)
            if feito is None:
                resto.append(parte)
                continue
            categoria, resposta, guardar = feito
            if categoria in ("pc desligar pendente", "pc reiniciar pendente"):
                i_energia = len(respostas)
            privada = privada or categoria in (
                "memoria pendente", "memoria listar", "midia tocando", "midia tocar",
                "lembrete listar", "briefing",
            )
            print(f"  turno: {categoria}")  # categoria, nunca o texto
            categorias.append(categoria.split()[0])
            if guardar:  # o LLM vê a resposta (ou o texto dado) nos próximos turnos
                memoria.registrar(parte, guardar if isinstance(guardar, str) else resposta)
            respostas.append(resposta)
        # Uma pendência por vez: desligar/reiniciar junto com outra pergunta na mesma fala
        # (fechar, lembretes, memória) é retirado; a outra pergunta fica.
        if energia_pendente[0] is not None and (
                fechar_pendente[0] is not None or cancelar_lembretes_pendente[0]
                or confirmacao.pendente is not None):
            energia_pendente[0] = None
            print("  turno: pc pendente descartado (outra pergunta na mesma fala)")
            if i_energia is not None:
                respostas[i_energia] = PC_UM_DE_CADA_VEZ
        if "agenda" in categorias:
            agenda_no_turno[0] = turno_n[0]
        if resto:
            print("  turno: LLM")
            if tela is not None:
                tela.estado("pensando")
            pergunta = texto if not respostas else " e ".join(resto)
            t0 = time.monotonic()
            msgs = memoria.mensagens(pergunta, com_data(cfg, pergunta))
            rota = skills.rotear(cfg, pergunta, tools)
            extra_turno = rota.instrucao
            motivos: set[str] = set()
            if turno_n[0] - agenda_no_turno[0] <= turnos_agenda:
                motivos.add("agenda")
            bloco_rag = ""
            if indice_rag is not None and "notas" in rota.skills:
                trechos_rag = indice_rag.buscar(pergunta, limite=max_trechos_rag,
                                                min_cobertura=min_cobertura_rag)
                bloco_rag = rag_fts.formatar_contexto(trechos_rag, max_chars=max_chars_rag)
                if bloco_rag:
                    extra_turno = f"{extra_turno}\n\n{bloco_rag}".strip()
                    motivos.add("rag")
                    ultimo_rag[:] = [bloco_rag, turno_n[0]]
                    if verboso:
                        print(f"  (RAG FTS5: {len(trechos_rag)} trecho(s))")
            if not bloco_rag and indice_rag is not None:
                if (not rota.ferramentas and ultimo_rag[0]
                        and turno_n[0] - ultimo_rag[1] <= turnos_rag
                        and rag_fts.eh_continuacao(pergunta, ultimo_rag[0])):
                    extra_turno = f"{extra_turno}\n\n{ultimo_rag[0]}".strip()
                    if verboso:
                        print("  (RAG FTS5: continuação do turno anterior)")
                elif ultimo_rag[0]:
                    # Assunto mudou (ex.: "me conta uma piada"): descarta notas para não vazar depois.
                    ultimo_rag[:] = ["", -99]
            msgs_envio = skills.aplicar_instrucao(msgs, extra_turno)
            if verboso:
                print(f"  (skills: {', '.join(rota.skills)}; "
                      f"{len(rota.ferramentas)}/{len(tools or [])} tools)")
            ferr = rota.ferramentas or None
            motivos_f = frozenset(motivos)
            resposta = pensar(lambda: conversar(cfg, pergunta, msgs_envio,
                                                ferramentas=ferr, motivos=motivos_f))
            if resposta is None:  # interrompido pensando: nada na memória nem na fala
                ultimo[0] = time.monotonic()
                return False
            medidas["llm_s"] = time.monotonic() - t0
            if verboso:
                print(f"  (chat {_ULTIMO_LLM} {time.monotonic() - t0:.1f}s; "
                      f"{len(memoria.trocas)} trocas na memória)")
            chamadas = resposta.get("tool_calls", []) if isinstance(resposta, dict) else []
            if chamadas:
                # O modelo escolheu; o código valida e executa (lista fechada). Fora da
                # memória, como os comandos: o histórico com "Abrindo..." ensinava o
                # modelo a responder em texto em vez de chamar a ferramenta.
                for nome, fala in ferramentas.executar(cfg, chamadas, pergunta, abrir_comando,
                                                       pedir_confirmacao=lambda a: pedir_energia(a, pergunta),
                                                       repo_lembretes=repo_ferr):
                    print(f"  turno: ferramenta {nome}")  # o nome, nunca os argumentos
                    # título/artista e texto de lembrete fora do log, como no parser
                    privada = privada or nome == "midia" or nome in ferramentas.NOMES_LEMBRETE
                    if fala:  # "" = a pergunta de energia já foi feita nesta fala
                        respostas.append(fala)
            else:
                texto_llm = resposta.get("content", "") if isinstance(resposta, dict) else resposta
                texto_llm = encurtar_resposta(texto_llm,
                                              int(cfg["servidor"].get("max_frases", 2)))
                if afirma_acao(texto_llm):
                    # Mentira: afirma uma ação sem ter chamado ferramenta. Fala trocada e fora
                    # da memória (o histórico com a mentira ensinaria o modelo a repeti-la).
                    print("  turno: LLM sem ferramenta")
                    respostas.append("Não consegui fazer isso, senhor. Tente pedir de outro jeito.")
                else:
                    memoria.registrar(pergunta, texto_llm)
                    fato_usado = fatos.fato_reutilizado(texto_llm) if fatos is not None and texto_llm else None
                    if fato_usado is not None:
                        # a resposta repete um fato guardado: o log mostra só categoria e tamanho
                        privada = True
                        print(f"  (resposta com fato da memória, categoria {fato_usado.categoria}; "
                              f"{len(texto_llm)} caracteres)")
                    respostas.append(texto_llm or "Desculpe, senhor, não tenho resposta para isso.")
        else:
            medidas["sem_llm"] = "+".join(categorias)
        medidas["t_resposta"] = time.monotonic()
        dizer(" ".join(respostas), privado=privada)
        if verboso:
            mostrar_turno(medidas, voz)
        ultimo[0] = time.monotonic()
        return False

    # Aberto já mudo: o transitório de abertura do pw-record cai durante a saudação.
    perm_ativa = avisos is not None and bool(pcfg and pcfg.get("ativo"))

    def atender_pedido() -> None:
        """Pedido de permissão entre turnos: descarta perguntas da sessão (o "sim" de uma
        não vai para a outra), atende e renova a inatividade."""
        mic.silenciar()
        ao_ouvir = ((lambda: tela.estado("ouvindo", "aprovar ou negar"))
                    if tela is not None else None)
        atender_permissao(cfg, avisos, mic, voz, pcfg,
                          lambda t: dizer(t, interrompivel=False, privado=True,
                                          permissao=True),
                          verboso, antes=limpar_pendencias, ao_ouvir=ao_ouvir)
        ultimo[0] = time.monotonic()

    mic = EscutaContinua(Microfone(cfg), float(s.get("fila_max_s", 2.0)))
    fim_transitorio = time.monotonic() + float(g["descartar_abertura_s"])
    try:
        encerrar = False
        if pedido_inicial:
            ultimo[0] = time.monotonic()
            encerrar = processar_texto(pedido_inicial, {"sem_llm": "despertar"})
        else:
            dizer(saudacao(cfg), interrompivel=False)  # o transitório de abertura cai aqui
            resumo_do_dia()
            ultimo[0] = time.monotonic()
        while not encerrar:
            if verboso and tela is not None and cpu_ini is None:
                cpu_ini, t_janela = tela.cpu_janela_s(), time.monotonic()
            # Interrompido por voz: a escuta já grava o novo pedido; o de permissão espera.
            if perm_ativa and interrupcao[0] != "voz" and avisos.tem_pedido.is_set():
                atender_pedido()
            if inatividade - (time.monotonic() - ultimo[0]) <= 0:
                motivo[0] = f"{inatividade:.0f} s sem fala"
                dizer(fim_com_energia(aviso_fim), interrompivel=False)
                break
            # Volta a ouvir: depois do eco da fala, do bipe (tocado com a escuta muda,
            # só avisa que pode falar) e do transitório de abertura, o que vier por último.
            aceitar_em = max(fim_fala[0] + eco, fim_transitorio)
            if interrupcao[0] == "voz":
                # Interrompido falando: a escuta já está gravando o novo pedido (sem bipe).
                aceitar_em = time.monotonic()
            else:
                if s.get("bipe_ouvindo", True):
                    tocar_bipe(cfg)
                    aceitar_em = max(aceitar_em,
                                     time.monotonic() + float(g["descartar_apos_bipe_s"]))
                mic.ouvir(aceitar_em)
            interrupcao_antes, interrupcao[0] = interrupcao[0], None
            restante = max(0.5, inatividade - (time.monotonic() - ultimo[0]))
            if tela is not None:
                tela.estado("ouvindo", f"encerra em {restante:.0f} s sem fala")
            medidas: dict = {"ouvir_s": max(aceitar_em, time.monotonic()) - fim_fala[0]}
            print("🎙  Ouvindo…")
            det.reiniciar()
            espera_pedido = (avisos.tem_pedido.is_set
                             if perm_ativa and interrupcao_antes != "voz" else None)
            wav = gravar_fala(cfg, mic, verboso, espera_fala_s=restante, detector=det,
                              ao_nivel=nivel_mic, medidas=medidas, interromper=espera_pedido)
            mic.silenciar()  # STT, LLM e a resposta falada não entram na próxima gravação
            if wav is PEDIDO:
                continue  # o começo do laço atende o pedido de permissão
            if wav is PALMAS:
                if cancelar_armado():  # palmas no prazo desarmam e a sessão continua
                    continue
                motivo[0] = "duas palmas"
                dizer(aviso_fim, interrompivel=False)
                break
            if wav is None:
                continue  # o começo do laço confere a inatividade
            if salvar_audio:
                try:
                    print(f"  💾 áudio salvo: {salvar_wav_debug(wav).relative_to(PASTA)}")
                except OSError as e:
                    print(f"  ⚠ não consegui salvar o áudio: {e}")
            if tela is not None:
                tela.estado("transcrevendo")
            t_stt = time.monotonic()
            r = transcrever(cfg, wav)
            medidas["stt_s"] = time.monotonic() - t_stt
            texto = (r.get("text") or "").strip()
            recusa = filtro.avaliar(r)
            if recusa or filtro.incerta(r):
                # Ruído/STT incerto: nunca confirma desligar e, com o prazo correndo, cancela
                # (pode ter sido um "cancela" mal ouvido).
                if cancelar_armado():
                    continue
                if energia_pendente[0] is not None:
                    energia_pendente[0] = None
                    print("  turno: pc pendente descartado")
            if recusa:
                print("  turno: filtrado")  # categoria sem o texto; o motivo só no -v
                if verboso:
                    print(f"  (ignorado: {recusa}; STT {medidas['stt_s']:.2f}s)")
                continue  # transcrição recusada não renova a inatividade
            if filtro.incerta(r):
                mascara_inc = fala_privada(texto)
                print(f"  Você: {mascara_inc if mascara_inc is not None else texto}")
                if tela is not None:
                    tela.mensagem("voce", texto)
                print("  turno: incerto")  # categoria; o valor só no -v
                if verboso:
                    print(f"  (logprob {r['logprob']:.2f} < {filtro.min_logprob:.2f})")
                ultimo[0] = time.monotonic()
                dizer(NAO_ENTENDI)
                continue
            encerrar = processar_texto(texto, medidas)
    finally:
        mic.fechar()
        if lemb_local and repo_lemb is not None:
            repo_lemb.fechar()
        if verboso and mic.perdidos_fila:
            print(f"  ({mic.perdidos_fila} blocos de áudio perdidos por fila cheia)")
        print(f"🔴 Sessão encerrada ({motivo[0]}).")
        if tela is not None:
            tela.estado("encerrada", motivo[0])
            if cpu_ini is not None:
                cpu_fim, dur = tela.cpu_janela_s(), time.monotonic() - t_janela
                if cpu_fim is not None and dur > 1:
                    print(f"  (Chrome da tela: {100 * (cpu_fim - cpu_ini) / dur:.0f}% de um "
                          f"núcleo em média durante {dur:.0f} s)")
            time.sleep(1.5)  # deixa a página apagar suavemente antes de a janela fechar
            tela.fechar_janela()
    return desarmou[0]


def carregar_stt(cfg: dict, verboso: bool) -> None:
    """Carrega o Whisper local uma vez; se falhar, segue com o servidor."""
    global _TRANSCRITOR
    if cfg.get("stt", {}).get("backend", "servidor") != "local":
        if verboso:
            print("  STT: servidor (/v1/speech/transcribe)")
        return
    from stt_local import TranscritorLocal
    pre_carregar = _NUVEM is None or cfg.get("llm_nuvem", {}).get("pre_carregar_local", True)
    if cfg["stt"].get("device", "cpu") == "cuda" and pre_carregar:
        # O LLM vai para a GPU antes do Whisper: se o Whisper ocupar a memória primeiro, o
        # Ollama põe parte do LLM na CPU (medido: ~21%, metade da velocidade).
        t0 = time.monotonic()
        try:
            conversar(cfg, "Responda só: ok.", so_local=True)
            if verboso:
                print(f"  LLM carregado antes do STT na GPU em {time.monotonic() - t0:.1f}s")
        except (RuntimeError, OSError) as e:
            print(f"  ⚠ não consegui carregar o LLM antes do STT: {e}")
    try:
        _TRANSCRITOR = TranscritorLocal(cfg, PASTA, verboso)
    except RuntimeError as e:
        print(f"⚠ STT local indisponível: {e}. Usando o servidor.")


def mostrar_turno(medidas: dict, voz: "Voz | None") -> None:
    """Uma linha por turno: onde foi o tempo entre você parar de falar e ele começar."""
    fala = getattr(voz, "ultima_medida", None) or {}
    t_som = fala.get("t_som") or medidas.get("t_resposta")  # sem voz: quando o texto saiu
    partes = []
    if "ouvir_s" in medidas:  # do fim da fala anterior do Jarvis até voltar a ouvir
        partes.append(f"voltou a ouvir em {medidas['ouvir_s']:.2f}s")
    partes.append(f"silêncio {medidas.get('silencio_s', 0):.2f}s")
    if medidas.get("motivo") == "limite máximo":
        partes[-1] = "limite máximo (sem espera de silêncio)"
    partes.append(f"STT {medidas.get('stt_s', 0):.2f}s")
    partes.append(f"LLM {medidas['llm_s']:.2f}s" if "llm_s" in medidas
                  else f"LLM — ({medidas.get('sem_llm', 'comando')})")
    if fala.get("primeiro_audio_s") is not None:
        partes.append(f"Piper 1º áudio {fala['primeiro_audio_s']:.2f}s")
    if t_som is not None and "t_parou" in medidas:
        partes.append(f"total parou→falou {t_som - medidas['t_parou']:.2f}s")
    print("  ⏱ turno: " + " | ".join(partes))


def verificar_perfil() -> str | None:
    """Aviso sobre o USER.md que o servidor do OpenJarvis injeta no prompt, ou None se ok.

    Lê o caminho de [memory_files] (user_path / persona_name) e o limite de
    [system_prompt] user_max_chars do config do OpenJarvis, como o servidor faz.
    """
    base = Path(os.environ.get("OPENJARVIS_HOME", "~/.openjarvis")).expanduser()
    try:
        oj = tomllib.loads((base / "config.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        oj = {}
    mf = oj.get("memory_files", {})
    persona = mf.get("persona_name", "")
    if persona == "none":
        return None  # perfil desligado de propósito
    if persona:
        caminho = base / "personas" / persona / "USER.md"
    else:
        caminho = Path(mf.get("user_path", str(base / "USER.md"))).expanduser()
    limite = int(oj.get("system_prompt", {}).get("user_max_chars", 1500))
    try:
        texto = caminho.read_text(encoding="utf-8")
    except OSError:
        return f"perfil não encontrado em {caminho} (o servidor não terá fatos sobre você)"
    # Títulos markdown e comentários não contam como conteúdo.
    conteudo = re.sub(r"(?s)<!--.*?-->", "", texto)
    conteudo = "\n".join(l for l in conteudo.splitlines() if l.strip() and not l.lstrip().startswith("#"))
    if not conteudo.strip():
        return f"perfil vazio em {caminho} (veja perfil.exemplo.md)"
    if len(texto) > limite:
        return (f"perfil com {len(texto)} caracteres em {caminho}: o servidor corta acima de "
                f"{limite} ([system_prompt] user_max_chars)")
    return None


def iniciar_tela(cfg: dict) -> "Tela | None":
    t = cfg.get("tela", {})
    if not (t.get("ativo", False) and cfg.get("sessao", {}).get("ativo", False)):
        return None
    from tela import Tela
    try:
        tela = Tela(int(t.get("porta", 8765)), PASTA, legenda=bool(t.get("legenda", True)),
                    legenda_s=float(t.get("legenda_segundos", 6)),
                    tela_cheia=bool(t.get("tela_cheia", False)),
                    tamanho=tuple(t.get("tamanho", (360, 360))))
        tela.iniciar()
    except (OSError, ValueError) as e:
        print(f"⚠ Tela indisponível: {e}. Seguindo sem tela.")
        return None
    print(f"Tela da sessão em {tela.url}")
    return tela


def _stt_em_cpu() -> bool:
    """True se o TranscritorLocal estiver rodando na CPU (ex.: caiu para a reserva)."""
    atual = getattr(_TRANSCRITOR, "atual", None)
    return bool(atual and len(atual) >= 2 and atual[1] == "cpu")


def modo_escuta(cfg: dict, verboso: bool, voz: "Voz | None" = None,
                salvar_audio: bool = False, tela: "Tela | None" = None) -> None:
    det = DetectorPalmas(cfg)
    espera = float(cfg["palmas"]["espera_apos_ativar_s"])
    em_sessao = bool(cfg.get("sessao", {}).get("ativo", False))
    d = cfg.get("despertar", {})
    despertar_cfg = bool(d.get("ativo", False)) and em_sessao
    apos_palmas = bool(d.get("apos_palmas", True))
    min_fala_s = float(d.get("min_fala_s", 0.12))
    max_fala_s = float(d.get("max_fala_s", 6.0))
    intervalo_min_s = float(d.get("intervalo_min_s", 0.5))
    limiar_despertar = float(d.get("silencio_rms", cfg["gravacao"]["silencio_rms"]))
    silencio_despertar_s = float(d.get("silencio_s", 0.8))
    eco_s = float(cfg.get("sessao", {}).get("eco_s", 0.4))
    bipe_max_s = float(cfg["gravacao"]["bipe_max_s"])
    cfg_filtro_desp = {**cfg, "filtro": {
        **cfg.get("filtro", {}),
        "min_logprob": float(d.get("min_logprob", -1.3)),
    }}
    filtro_despertar = FiltroTranscricao(cfg_filtro_desp)
    armado = despertar_cfg and not apos_palmas
    aviso_cpu_dado = False
    if armado and _stt_em_cpu():
        print("  ⚠ despertar por voz desligado: STT na CPU")
        aviso_cpu_dado = True
        armado = False

    sessao_ativa = threading.Event()
    avisos = mcp_voz.iniciar_servidor(cfg, voz, sessao_ativa.is_set)
    # Pedidos de permissão por voz (Bloco C): só com [permissoes] ativo e o servidor no ar.
    pcfg = permissoes.ler_config(cfg)
    perm_ativa = avisos is not None and pcfg["ativo"]
    if perm_ativa:
        avisos.registrar_consumidor(True)
    entregador_lemb: lembretes.EntregadorVoz | None = None
    repo_lemb = lembretes.abrir(cfg, PASTA)
    disparador_lemb: lembretes.Disparador | None = None
    if repo_lemb is not None:
        if avisos is not None:
            disparador_lemb = lembretes.Disparador(repo_lemb, avisos.receber)
            disparador_lemb.iniciar()
        elif voz is not None:
            entregador_lemb = lembretes.EntregadorVoz(
                voz, em_sessao=sessao_ativa.is_set, trava=mcp_voz.TRAVA_FALA
            )
            disparador_lemb = lembretes.Disparador(repo_lemb, entregador_lemb.receber)
            disparador_lemb.iniciar()
    monitor_notif: notificacoes.Monitor | None = None
    if avisos is None and cfg.get("notificacoes", {}).get("ativo", False):
        print("  ⚠ notificações: precisam do [mcp_voz] ligado; recurso desligado")
    if avisos is not None and cfg.get("notificacoes", {}).get("ativo", False):
        monitor_notif = notificacoes.Monitor(cfg, avisos.receber)
        monitor_notif.iniciar()
    if tela is not None and cfg.get("painel", {}).get("ativo", False):
        aulas_painel = agenda.carregar_agenda(PASTA / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
        fuso_painel = cfg["servidor"].get("fuso") or "America/Manaus"
        tela.definir_painel(lambda: painel.dados(
            cfg, agora_no_fuso(fuso_painel), repo_lembretes=repo_lemb,
            cliente_routinely=_ROUTINELY, aulas=aulas_painel))
    ponte_musica = midia.iniciar_ponte()
    if avisos is not None and verboso:
        print(f"  MCP voz: ouvindo avisos em 127.0.0.1:{avisos.porta}")
    if ponte_musica is not None and verboso:
        print(f"  Mídia: ponte da extensão em 127.0.0.1:{ponte_musica.porta}")
    if armado:
        print(f"Escutando… diga 'Jarvis' ou bata duas palmas (limiar {det.limiar:.2f}). Ctrl+C para sair.")
    else:
        print(f"Escutando… bata duas palmas (limiar {det.limiar:.2f}). Ctrl+C para sair.")

    def falar_sem_trava(texto: str) -> bool:
        """Para atender_permissao fora da sessão: quem chama já segura TRAVA_FALA. Voz de
        voz_permissao (local; a normal, Fish, com voz_nuvem). False se a voz falhou."""
        try:
            voz_permissao(voz, pcfg).falar(texto)
        except Exception as e:  # nunca o texto: a frase do pedido tem o comando
            print(f"  ⚠ Voz falhou ({type(e).__name__}).")
            return False
        return True

    def liberar_avisos() -> None:
        if sessao_ativa.is_set():
            sessao_ativa.clear()
            if avisos is not None:
                avisos.drenar_fila()
            if entregador_lemb is not None:
                entregador_lemb.drenar_fila()

    try:
        while True:
            pedido_despertar: str | None = None
            ativou_por_voz = False
            try:
                # O mesmo Microfone serve para escutar as palmas, tocar o bipe e gravar a
                # fala; só é fechado antes das requisições HTTP (que levam segundos e
                # encheriam o pipe). `espera` (>= transitório de abertura) é descartado.
                with Microfone(cfg) as mic:
                    sem_fone = getattr(mic, "sem_fone", "")
                    if sem_fone:
                        print(f"  🎙  microfone: {'interno (sem fone)' if mic.alvo else 'padrão'}")
                    mic.descartar(espera)
                    det.reiniciar()
                    captura = CapturaFala(
                        cfg, mic.taxa, mic.amostras_bloco,
                        silencio_rms=limiar_despertar,
                        silencio_s=silencio_despertar_s,
                        max_fala_s=max_fala_s,
                        descartar_longa=True,
                    )
                    proximo_medidor = 0.0
                    proxima_checagem = mic.tempo + 3.0
                    proxima_tentativa = 0.0
                    pos_aviso_ate = 0.0
                    trocou = False
                    pedido_perm = False
                    while True:
                        t = mic.tempo
                        # Fone conectado/desconectado: reabre no microfone certo.
                        if sem_fone and t >= proxima_checagem:
                            proxima_checagem = t + 3.0
                            if mic.escolher_alvo() != mic.alvo:
                                trocou = True
                                break
                        if perm_ativa and avisos.tem_pedido.is_set():
                            pedido_perm = True
                            break
                        bloco = mic.ler_bloco()
                        pico, rms = medir(bloco)
                        if verboso and t >= proximo_medidor:
                            barra = "#" * int(min(pico, 1.0) * 40)
                            print(f"\r  pico {pico:4.2f} |{barra:<40}|", end="", flush=True)
                            proximo_medidor = t + 0.2
                        if det.processar(pico, t):
                            break
                        if armado:
                            if _stt_em_cpu():
                                if not aviso_cpu_dado:
                                    print("  ⚠ despertar por voz desligado: STT na CPU")
                                    aviso_cpu_dado = True
                                armado = False
                                captura.reiniciar()
                                continue
                            if mcp_voz.TRAVA_FALA.locked():
                                captura.reiniciar()
                                pos_aviso_ate = max(pos_aviso_ate, t + eco_s)
                                continue
                            if t < pos_aviso_ate or t < proxima_tentativa:
                                continue
                            wav_d = captura.processar(bloco, t, rms=rms)
                            if wav_d is not None:
                                # Inclui os blocos iniciais de confirmação na duração real da palavra.
                                dur = captura.fala_s + captura.n_inicio * captura.bloco_s
                                captura.reiniciar()
                                if min_fala_s <= dur <= max_fala_s:
                                    t0_stt = time.monotonic()
                                    try:
                                        r_d = transcrever(cfg, wav_d)
                                    except (RuntimeError, OSError) as e:
                                        if verboso:
                                            print(f"\n  despertar: erro STT ({e})")
                                        r_d = None
                                    decorrido = time.monotonic() - t0_stt
                                    if _stt_em_cpu():
                                        if not aviso_cpu_dado:
                                            print("  ⚠ despertar por voz desligado: STT na CPU")
                                            aviso_cpu_dado = True
                                        armado = False
                                    resto_d = None
                                    motivo_ign = "erro"
                                    if r_d is not None:
                                        if filtro_despertar.avaliar(r_d):
                                            motivo_ign = "filtrado"
                                        elif filtro_despertar.incerta(r_d):
                                            motivo_ign = "incerto"
                                        else:
                                            resto_d = eh_despertar(
                                                cfg, (r_d.get("text") or "").strip())
                                            if resto_d is None:
                                                motivo_ign = "sem palavra"
                                    if resto_d is not None:
                                        pedido_despertar = resto_d
                                        ativou_por_voz = True
                                        break
                                    if verboso:
                                        print(f"\n  despertar: ignorado ({motivo_ign})")
                                    # Drena o atraso no pipe durante o STT (ou reabre se passou de bipe_max_s).
                                    if decorrido > bipe_max_s:
                                        mic.fechar()
                                        mic.abrir()
                                        mic.descartar(espera)
                                        proxima_checagem = mic.tempo + 3.0
                                        pos_aviso_ate = 0.0
                                    elif decorrido > 0:
                                        mic.descartar(decorrido)
                                    det.reiniciar()
                                    proxima_tentativa = mic.tempo + intervalo_min_s
                                else:
                                    if verboso:
                                        print(f"\n  despertar: ignorado (curto {dur:.2f}s)")
                                    proxima_tentativa = t + intervalo_min_s
                    if trocou:
                        continue  # reabre o Microfone com o novo alvo
                    if pedido_perm:
                        # Sem sessão: fala o pedido e ouve a janela curta sob TRAVA_FALA (avisos
                        # esperam). Depois reabre o Microfone: palmas e despertar recomeçam do
                        # zero, sem a própria fala nem a resposta do senhor.
                        if verboso:
                            print()
                        sessao_ativa.set()
                        try:
                            with mcp_voz.TRAVA_FALA:
                                atender_permissao(cfg, avisos, mic, voz, pcfg,
                                                  falar_sem_trava, verboso)
                        finally:
                            liberar_avisos()
                        continue
                    if verboso:
                        print()
                    print("🎙  Despertado por voz!" if ativou_por_voz else "👏👏 Ativado!")
                    # Nos dois modos: avisos novos esperam o fim do atendimento.
                    sessao_ativa.set()
                    if not em_sessao:  # modo antigo: duas palmas = uma pergunta
                        if mcp_voz.TRAVA_FALA.locked():
                            with mcp_voz.TRAVA_FALA:  # aviso em curso: não gravar por cima
                                pass
                            mic.fechar()  # o áudio acumulado no pipe tem o aviso
                            mic.abrir()
                            mic.descartar(espera)
                        posicionar_apos_bipe(cfg, mic)
                        print("🎙  Fale agora (para sozinho após o silêncio)...")
                        wav = gravar_fala(cfg, mic, verboso)
            except (RuntimeError, OSError) as e:
                liberar_avisos()
                print(f"\n  Falha no microfone: {e}. Tentando de novo em 3 s (Ctrl+C para sair)...")
                time.sleep(3)
                continue
            if em_sessao:
                # O microfone de escuta já foi fechado; a sessão abre o seu e o mantém até o fim.
                desarmou = False
                try:
                    desarmou = bool(executar_sessao(
                        cfg, voz, tela, verboso, salvar_audio,
                        pedido_inicial=pedido_despertar,
                        repo_lembretes=repo_lemb,
                        lembretes_disparador_ativo=(disparador_lemb is not None),
                        avisos=avisos if perm_ativa else None,
                        pcfg=pcfg if perm_ativa else None,
                    ))
                except (RuntimeError, OSError) as e:
                    print(f"  Erro na sessão: {e}")
                else:
                    if desarmou:
                        armado = False
                    elif despertar_cfg:
                        if _stt_em_cpu():
                            if not aviso_cpu_dado:
                                print("  ⚠ despertar por voz desligado: STT na CPU")
                                aviso_cpu_dado = True
                            armado = False
                        else:
                            armado = True
                finally:
                    liberar_avisos()
                if armado:
                    print("Escutando… diga 'Jarvis' ou bata duas palmas (Ctrl+C para sair)")
                else:
                    print("Escutando… bata duas palmas (Ctrl+C para sair)")
                continue
            if salvar_audio and wav is not None:
                try:
                    caminho = salvar_wav_debug(wav)
                    print(f"  💾 áudio salvo: {caminho.relative_to(PASTA)}")
                except OSError as e:
                    print(f"  ⚠ não consegui salvar o áudio: {e}")
            try:
                responder(cfg, wav, voz)
            except (RuntimeError, OSError) as e:
                print(f"  Erro: {e}")
            finally:
                liberar_avisos()
            print("Escutando… (Ctrl+C para sair)")
    finally:
        if monitor_notif is not None:
            monitor_notif.parar()
        if disparador_lemb is not None:
            disparador_lemb.parar()
        if entregador_lemb is not None:
            entregador_lemb.parar()
        if repo_lemb is not None:
            repo_lemb.fechar()
        if avisos is not None:
            if perm_ativa:
                avisos.registrar_consumidor(False)  # libera um pendente com ask
            avisos.parar()
        midia.parar_ponte()


def _maiores_picos(picos: list[tuple[float, float]], n: int, separacao: float) -> list[float]:
    """Os `n` maiores picos separados por pelo menos `separacao` segundos."""
    escolhidos: list[tuple[float, float]] = []
    for t, p in sorted(picos, key=lambda x: -x[1]):
        if all(abs(t - te) >= separacao for te, _ in escolhidos):
            escolhidos.append((t, p))
            if len(escolhidos) == n:
                break
    return [p for _, p in escolhidos]


def modo_calibrar(cfg: dict, caminho: Path, salvar: bool) -> None:
    def coletar(segundos: float) -> list[tuple[float, float, float]]:
        # Um Microfone novo por fase: enquanto o input() espera, nenhum pw-record
        # fica enchendo o pipe com áudio velho.
        dados = []
        with Microfone(cfg) as mic:
            mic.descartar(float(cfg["gravacao"]["descartar_abertura_s"]))
            print("   gravando…", flush=True)
            fim = mic.tempo + segundos
            while mic.tempo < fim:
                t = mic.tempo
                pico, rms = medir(mic.ler_bloco())
                dados.append((t, pico, rms))
        print("   ok")
        return dados

    n_suav = int(cfg["gravacao"]["suavizacao_blocos"])
    print(f"Cada fase descarta {cfg['gravacao']['descartar_abertura_s']} s ao abrir o microfone;"
          " comece só quando aparecer 'gravando…'.")
    input("1/3 Fique em silêncio (ambiente normal) e tecle Enter; medindo 3 s...")
    ambiente = coletar(3.0)
    input("2/3 Tecle Enter e, ao ver 'gravando…', bata 3 palmas espaçadas (5 s)...")
    palmas = coletar(5.0)
    input("3/3 Tecle Enter e, ao ver 'gravando…', fale uma frase normal (4 s)...")
    fala = coletar(4.0)

    # Pico: usa o máximo do ambiente (qualquer ruído acima dele dispararia palmas).
    # RMS: usa a série suavizada, a mesma que gravar_fala usa para decidir.
    amb_pico = max(p for _, p, _ in ambiente)
    amb_suave = suavizar([r for _, _, r in ambiente], n_suav)
    fala_suave = suavizar([r for _, _, r in fala], n_suav)
    amb_p90, amb_max = float(np.percentile(amb_suave, 90)), max(amb_suave)
    fala_p50, fala_p90 = (float(v) for v in np.percentile(fala_suave, [50, 90]))
    top = _maiores_picos([(t, p) for t, p, _ in palmas], 3, 0.15)
    palma_min = min(top) if top else 0.0

    print(f"\n  Ambiente: pico máx {amb_pico:.3f}; RMS suavizado p90 {amb_p90:.4f}, máx {amb_max:.4f}")
    print(f"  Palmas:   picos {', '.join(f'{p:.3f}' for p in top)} (menor {palma_min:.3f})")
    print(f"  Fala:     RMS suavizado p50 {fala_p50:.4f}, p90 {fala_p90:.4f}")

    if amb_p90 >= fala_p50:
        print("\n  ⚠ O ruído (p90) não fica abaixo da fala (p50): não dá para separar silêncio"
              " de fala. Aproxime-se do microfone, aumente o ganho ou reduza o ruído."
              " Nenhum valor sugerido.")
        return
    if palma_min <= amb_pico * 1.2:
        print("\n  ⚠ As palmas quase não se destacam do ruído. Aproxime-se do microfone,"
              " aumente o ganho ou reduza o ruído e calibre de novo. Nada foi salvo.")
        return
    limiar = min(0.95, max(0.05, amb_pico + 0.5 * (palma_min - amb_pico)))
    silencio = (amb_p90 + fala_p90) / 2
    print(f"\n  Sugestão: limiar = {limiar:.3f}   silencio_rms = {silencio:.3f}")
    if amb_max >= silencio:
        print(f"  ⚠ Picos do ambiente ({amb_max:.3f}) passam do silencio_rms sugerido:"
              " ruídos podem prolongar a gravação ou iniciar fala falsa.")
    if salvar:
        salvar_valores(caminho, {"limiar": limiar, "silencio_rms": silencio})
        print(f"  Salvo em {caminho}")
    else:
        print("  (use --salvar para gravar esses valores no config)")


def _sigterm(signum, frame):
    raise KeyboardInterrupt  # "systemctl --user stop" passa pelo mesmo caminho do Ctrl+C


def main() -> None:
    global _ROUTINELY, _NUVEM, _SO_NUVEM
    signal.signal(signal.SIGTERM, _sigterm)
    ap = argparse.ArgumentParser(description="Ativador por duas palmas para o OpenJarvis local.")
    ap.add_argument("--config", type=Path, default=CONFIG_PADRAO)
    ap.add_argument("--calibrar", action="store_true", help="mede ruído, palmas e fala")
    ap.add_argument("--salvar", action="store_true", help="com --calibrar, grava os valores no config")
    ap.add_argument("--testar-servidor", action="store_true", help="só verifica a API, sem microfone")
    ap.add_argument("--testar-voz", metavar="TEXTO",
                    help="só fala TEXTO com a voz configurada (sem microfone nem servidor)")
    ap.add_argument("--testar-nuvem", action="store_true",
                    help="manda um pedido curto ao Gemini de [llm_nuvem] (gasta 1 pedido da cota)")
    ap.add_argument("--testar-fish", action="store_true",
                    help="confere a FISH_API_KEY e mostra o crédito da API (não gasta crédito)")
    ap.add_argument("--testar-routinely", action="store_true",
                    help="busca a rotina de hoje no Routinely e mostra o resumo (sem microfone)")
    ap.add_argument("--testar-stt", type=Path, metavar="WAV",
                    help="transcreve um WAV com o [stt] configurado (sem microfone)")
    ap.add_argument("--voz", metavar="NOME",
                    help="sobrepõe [voz] modelo (ex.: pt_BR-jeff-medium; precisa estar em voices/)")
    ap.add_argument("--tom", type=float, metavar="T",
                    help=f"sobrepõe [voz] tom ({TOM_MIN}–{TOM_MAX}; menor = mais grave)")
    ap.add_argument("--velocidade", type=float, metavar="V",
                    help="sobrepõe [voz] velocidade (length_scale; > 1 mais lento)")
    ap.add_argument("--sem-tela", action="store_true", help="modo sessão sem abrir a tela local")
    ap.add_argument("--so-nuvem", action="store_true",
                    help="sem GPU: LLM só no Gemini, Whisper na CPU (também JARVIS_SO_NUVEM=1)")
    ap.add_argument("--salvar-audio", action="store_true",
                    help="salva cada WAV enviado ao servidor em debug_audio/ (para comparar_stt.py)")
    ap.add_argument("-v", "--verboso", action="store_true", help="mostra o medidor de volume")
    args = ap.parse_args()

    try:
        cfg = carregar_config(args.config)
    except ValueError as e:
        sys.exit(f"Erro no config: {e}")
    if args.so_nuvem or os.environ.get("JARVIS_SO_NUVEM") == "1":
        os.environ["CUDA_VISIBLE_DEVICES"] = ""  # nenhuma biblioteca deste processo vê a GPU
        cfg, _SO_NUVEM = aplicar_so_nuvem(cfg), True
        print("  Modo só nuvem: Gemini sem reserva local, Whisper "
              f"{cfg['stt']['modelo']} na CPU, GPU livre")
    if args.testar_servidor:
        sys.exit(0 if testar_servidor(cfg) else 1)
    if args.testar_voz is not None:
        try:
            com_fish(cfg, Voz(cfg, verboso=True, tom=args.tom, velocidade=args.velocidade,
                              voz=args.voz), True).falar(args.testar_voz)
        except KeyboardInterrupt:
            print("\nEncerrado.")
        except Exception as e:
            sys.exit(f"Voz falhou: {e}")
        return
    if args.testar_nuvem:
        nuvem = llm_nuvem.cliente({**cfg, "llm_nuvem": {**cfg.get("llm_nuvem", {}), "ativo": True}},
                                  PASTA)
        if nuvem is None:
            sys.exit("Falta GEMINI_API_KEY no .env.")
        t0 = time.monotonic()
        try:
            msg = nuvem.pedir({"messages": [{"role": "user", "content": "Responda só: ok."}],
                               "max_tokens": 10})
        except llm_nuvem.SemNuvem:
            sys.exit("Gemini não respondeu (motivo acima).")
        c = nuvem.cota.resumo()
        print(f"  Gemini {nuvem.modelo}: {time.monotonic() - t0:.2f}s -> {msg.get('content')!r} "
              f"(cota hoje: {c['usados_dia']}/{c['max_dia']})")
        return
    if args.testar_fish:
        k = voz_fish.chave(PASTA)
        if not k:
            sys.exit("Falta FISH_API_KEY no .env.")
        try:
            print(f"  Fish Audio: crédito da API {voz_fish.FishTTS({}, k).credito()}")
        except urllib.error.HTTPError as e:
            sys.exit(f"Fish Audio: HTTP {e.code}")
        except OSError as e:
            sys.exit(f"Fish Audio: sem resposta ({e.__class__.__name__})")
        return
    if args.testar_routinely:
        rt = routinely.cliente({**cfg, "routinely": {**cfg.get("routinely", {}), "ativo": True}},
                               PASTA)
        if rt is None:
            sys.exit("Routinely não configurado (ROUTINELY_API e ROUTINELY_TOKEN no .env).")
        agora = agora_no_fuso(cfg["servidor"].get("fuso") or "America/Manaus")
        t0 = time.monotonic()
        try:
            dados = rt.buscar(agora.date())
        except routinely.ErroRoutinely as e:
            sys.exit(f"Routinely: {e}")
        print(f"  {time.monotonic() - t0:.1f}s: {len(dados.get('blocks', []))} blocos, "
              f"{len(dados.get('commitments', []))} compromissos, "
              f"{len(dados.get('tasksDue', []))} tarefas com prazo")
        try:
            aulas_t = agenda.carregar_agenda(PASTA / cfg.get("agenda", {}).get("arquivo", "agenda.toml"))
        except (ValueError, OSError):
            aulas_t = None
        print("  " + routinely.resumo(dados, aulas_t, agora.date()))
        return
    if args.testar_stt is not None:
        carregar_stt(cfg, verboso=True)
        try:
            t0 = time.monotonic()
            r = transcrever(cfg, args.testar_stt.read_bytes())
            print(f"  {time.monotonic() - t0:.2f}s -> {r}")
        except (OSError, RuntimeError) as e:
            sys.exit(f"Transcrição falhou: {e}")
        return
    for prog in ("pw-record", "pw-play"):
        if shutil.which(prog) is None:
            sys.exit(f"{prog} não encontrado (precisa do PipeWire).")
    try:
        if args.calibrar:
            modo_calibrar(cfg, args.config, args.salvar)
        else:
            if not testar_servidor(cfg):
                print("Aviso: a API não respondeu; rode `jarvis gui` ou `jarvis start` antes.")
            if cfg.get("sessao", {}).get("ativo", False):
                try:
                    carregar_comandos(cfg)  # valida [comandos] antes de começar
                except ValueError as e:
                    sys.exit(f"Erro no config: {e}")
            try:
                data = prefixo_data(cfg["servidor"].get("fuso", ""))
            except ValueError as e:
                sys.exit(f"Erro no config: {e}")
            if args.verboso and data:
                print(f"  Data na mensagem do usuário: {data}")
            if args.verboso and (aviso := verificar_perfil()):
                print(f"  ⚠ {aviso}. Depois de editar, reinicie o servidor do OpenJarvis.")
            _NUVEM = llm_nuvem.cliente(cfg, PASTA)
            if _SO_NUVEM and _NUVEM is None:
                sys.exit("Modo só nuvem precisa da GEMINI_API_KEY no .env.")
            if _SO_NUVEM:
                print(f"  LLM: Gemini {_NUVEM.modelo} (sem reserva local)")
            elif _NUVEM is not None:
                print(f"  LLM: Gemini {_NUVEM.modelo} (reserva: {cfg['servidor']['modelo']} local)")
            carregar_stt(cfg, args.verboso)
            _ROUTINELY = routinely.cliente(cfg, PASTA)
            if _ROUTINELY is not None:  # mantém o dia de hoje em cache (o Render dorme)
                fuso_rt = cfg["servidor"].get("fuso") or "America/Manaus"
                _ROUTINELY.iniciar(lambda: agora_no_fuso(fuso_rt).date())
                print("  Routinely: ligado (atualiza em segundo plano)")
            if rag_fts.iniciar_indexacao(cfg, PASTA) is not None:
                print("  RAG: indexação em segundo plano")
            tela = None if args.sem_tela else iniciar_tela(cfg)
            try:
                modo_escuta(cfg, args.verboso,
                            carregar_voz(cfg, args.verboso, args.tom, args.velocidade, args.voz),
                            salvar_audio=args.salvar_audio, tela=tela)
            finally:
                if tela is not None:
                    tela.parar()  # fecha a janela e o servidor da tela
    except KeyboardInterrupt:
        print("\nEncerrado.")
    except (RuntimeError, OSError) as e:
        sys.exit(f"Erro: {e}")


if __name__ == "__main__":
    main()
