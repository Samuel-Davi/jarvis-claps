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

import numpy as np

HOST = "127.0.0.1"  # fixo de propósito: nunca falar com outra máquina
PASTA = Path(__file__).resolve().parent
CONFIG_PADRAO = PASTA / "config.toml"

# Módulos irmãos (sessao.py, tela.py), mesmo com `python -I` (que não põe a pasta do script no path).
if str(PASTA) not in sys.path:
    sys.path.insert(0, str(PASTA))
from sessao import (FiltroTranscricao, Memoria, achar_comando, agora_no_fuso,  # noqa: E402
                    carregar_comandos, com_data, eh_encerramento, executar_comando,
                    prefixo_data, saudacao)
import agenda  # noqa: E402

# Ignora HTTP_PROXY/HTTPS_PROXY do ambiente: as requisições vão direto ao localhost.
_HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------------------
# Configuração
# ---------------------------------------------------------------------------

def carregar_config(caminho: Path) -> dict:
    with caminho.open("rb") as f:
        cfg = tomllib.load(f)
    srv = cfg.get("servidor", {})
    if "host" in srv and srv["host"] != HOST:
        sys.exit(f"Recusado: este script só fala com {HOST} (config tem host={srv['host']!r}).")
    porta = srv.get("porta", 8000)
    if not isinstance(porta, int) or not 1 <= porta <= 65535:
        sys.exit(f"Porta inválida no config: {porta!r}")
    return cfg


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

class Microfone:
    """Lê blocos de PCM s16 mono do `pw-record` por pipe. Nada é escrito em disco."""

    def __init__(self, cfg: dict):
        a = cfg["audio"]
        self.taxa = int(a["taxa_hz"])
        self.amostras_bloco = int(self.taxa * a["bloco_ms"] / 1000)
        self.bytes_bloco = self.amostras_bloco * 2
        self.dispositivo = a.get("dispositivo", "")
        self.proc: subprocess.Popen | None = None
        self.amostras_lidas = 0

    @property
    def tempo(self) -> float:
        """Tempo do stream em segundos, contado pelas amostras lidas."""
        return self.amostras_lidas / self.taxa

    def abrir(self) -> None:
        cmd = ["pw-record", "--rate", str(self.taxa), "--channels", "1",
               "--format", "s16", "--raw"]
        if self.dispositivo:
            cmd += ["--target", self.dispositivo]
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

    def ouvir(self, aceitar_em: float) -> None:
        """Volta a aceitar blocos lidos a partir de `aceitar_em` (time.monotonic())."""
        with self._cond:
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

    def falar(self, texto: str, ao_nivel: Callable[[float], None] | None = None) -> None:
        """Fala e só retorna quando o áudio termina. Ctrl+C para a fala e propaga.

        Com `ao_nivel`, publica o nível (0..1) da voz a cada 50 ms, no ritmo da reprodução.
        """
        self.ultima_medida = None  # zera antes de qualquer retorno: o turno não reusa a anterior
        texto = limpar_para_fala(texto)
        if not texto:
            return
        # Sessão própria: quem encerra o pw-play no Ctrl+C é o Python (em _encerrar).
        player = subprocess.Popen(
            ["pw-play", "--rate", str(self.taxa), "--channels", "1",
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
        try:
            frases = iter(self.voz.synthesize(texto, syn_config=self.syn))
            while True:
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
                    fim_previsto = agenda.agendar_bloco(bloco.audio_float_array, self.taxa,
                                                        fim_previsto)
                dados = bloco.audio_int16_bytes
                amostras += len(dados) // 2
                player.stdin.write(dados)
                player.stdin.flush()
            player.stdin.close()
            player.wait()
            if agenda is not None:
                agenda.encerrar()
        except BaseException:
            _encerrar(player)
            if agenda is not None:
                agenda.encerrar()
            raise
        self.ultima_medida = {"primeiro_audio_s": primeiro, "sintese_s": sintese,
                              "audio_s": amostras / self.taxa, "t_som": t_som}
        if self.verboso:
            dur = amostras / self.taxa
            if dur:
                print(f"  voz: 1º áudio em {primeiro:.2f}s, síntese {sintese:.2f}s, "
                      f"áudio {dur:.2f}s (RTF {sintese / dur:.2f})")


def carregar_voz(cfg: dict, verboso: bool, tom: float | None = None,
                 velocidade: float | None = None, voz: str | None = None) -> "Voz | None":
    if not cfg.get("voz", {}).get("ativo", False):
        return None
    try:
        return Voz(cfg, verboso, tom=tom, velocidade=velocidade, voz=voz)
    except Exception as e:
        print(f"⚠ Voz indisponível: {e}. Seguindo só com texto.")
        return None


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


def gravar_fala(cfg: dict, mic: Microfone, verboso: bool = False,
                espera_fala_s: float | None = None,
                detector: "DetectorPalmas | None" = None,
                ao_nivel: Callable[[float], None] | None = None,
                medidas: dict | None = None) -> "bytes | None | object":
    """Grava na memória até o silêncio. Retorna um WAV (bytes) ou None se ninguém falou.

    Com `detector`, duas palmas antes de a fala começar retornam PALMAS.

    Decisões usam o RMS suavizado (mediana móvel de `suavizacao_blocos`). A fala
    começa após `inicio_fala_blocos` blocos suavizados seguidos acima de
    `silencio_rms`; termina com `silencio_s` contínuos abaixo dele. Com `medidas`, preenche
    silencio_s (espera do silêncio), fala_s, t_parou (time.monotonic() do fim da fala) e motivo.
    """
    g = cfg["gravacao"]
    lim = float(g["silencio_rms"])
    espera = float(g["espera_fala_s"] if espera_fala_s is None else espera_fala_s)
    n_suav = int(g["suavizacao_blocos"])
    n_inicio = int(g["inicio_fala_blocos"])
    bloco_s = mic.amostras_bloco / mic.taxa
    # Blocos recentes guardados antes de confirmar a fala, para não cortar o começo.
    pre: deque[tuple[np.ndarray, float, float]] = deque(maxlen=n_suav + n_inicio + 5)
    mm = MedianaMovel(n_suav)

    blocos: list[np.ndarray] = []
    rms_brutos: list[float] = []
    suaves: list[float] = []
    blocos_com_som = 0  # quantos blocos havia até o último bloco suavizado acima do limiar
    acima_seguidos = 0
    falando = False
    inicio = mic.tempo
    ultimo_som = inicio
    inicio_fala = inicio
    proximo_medidor = 0.0
    motivo = "silêncio"

    while True:
        bloco = mic.ler_bloco()
        t = mic.tempo
        pico, rms = medir(bloco)
        suave = mm.adicionar(rms)
        if ao_nivel is not None:
            ao_nivel(suave)

        if not falando:
            if detector is not None and detector.processar(pico, t):
                return PALMAS
            pre.append((bloco, rms, suave))
            acima_seguidos = acima_seguidos + 1 if suave >= lim else 0
            if acima_seguidos >= n_inicio:
                falando = True
                for b, r, s in pre:
                    blocos.append(b)
                    rms_brutos.append(r)
                    suaves.append(s)
                blocos_com_som = len(blocos)
                ultimo_som = inicio_fala = t
            elif t - inicio >= espera:
                if verboso:
                    print(f"\r  nenhuma fala acima de {lim:.3f} em {espera:.0f} s"
                          f" (último RMS suavizado {suave:.3f})" + " " * 10)
                return None
        else:
            blocos.append(bloco)
            rms_brutos.append(rms)
            suaves.append(suave)
            if suave >= lim:
                ultimo_som = t
                blocos_com_som = len(blocos)
            elif t - ultimo_som >= g["silencio_s"]:
                break

        if verboso and t >= proximo_medidor:
            print(f"\r  {t - inicio:4.1f}s  rms suav {suave:.3f}  limiar {lim:.3f}  "
                  f"{'FALANDO' if falando else 'esperando'}   ", end="", flush=True)
            proximo_medidor = t + 0.1
        if t - inicio >= g["max_gravacao_s"]:
            motivo = "limite máximo"
            break

    if not falando:
        # Limite atingido antes de a fala começar (na sessão, a espera pode passar de
        # max_gravacao_s): mesmo resultado de "ninguém falou".
        if verboso:
            print(f"\r  nenhuma fala acima de {lim:.3f} até o limite de gravação" + " " * 10)
        return None

    if medidas is not None:
        # O stream é lido em tempo real, então "agora - silêncio" é quando a fala acabou.
        medidas.update(silencio_s=t - ultimo_som, fala_s=ultimo_som - inicio_fala,
                       t_parou=time.monotonic() - (t - ultimo_som), motivo=motivo)

    # Corta o silêncio final, mantendo só `manter_silencio_s` depois do último som.
    manter = blocos_com_som + math.ceil(float(g["manter_silencio_s"]) / bloco_s)
    enviado = blocos[:manter]
    if verboso:
        print()
        _resumo_gravacao(suaves, rms_brutos, lim, bloco_s, len(enviado), motivo)
    elif motivo == "limite máximo":
        print("  (limite máximo de gravação atingido)")

    audio = np.concatenate(enviado)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(mic.taxa)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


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


def conversar(cfg: dict, texto: str, mensagens: list[dict] | None = None) -> str:
    """Sem `mensagens`, envia system_prompt + texto; o modo sessão passa o histórico pronto."""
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
    req = urllib.request.Request(
        _url(cfg, "/v1/chat/completions"), data=json.dumps(payload).encode(),
        method="POST", headers={"Content-Type": "application/json"},
    )
    resp = _requisitar(req, s["timeout_chat_s"])
    try:
        return resp["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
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
            voz.falar(resposta)  # bloqueia até o fim: o microfone só reabre depois
        except Exception as e:
            print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")


def executar_sessao(cfg: dict, voz: "Voz | None", tela: "Tela | None",
                    verboso: bool = False, salvar_audio: bool = False) -> None:
    """Sessão aberta por duas palmas: cumprimenta e conversa sem palmas até encerrar.

    Encerra com uma frase de [sessao] frases_encerrar, duas palmas enquanto ouve,
    ou `inatividade_s` sem fala aceita. O microfone fica aberto a sessão inteira
    (EscutaContinua); o que ele capta durante STT, LLM, fala do Jarvis e `eco_s`
    depois dela é descartado.
    """
    s = cfg["sessao"]
    inatividade = float(s.get("inatividade_s", 20))
    aviso_fim = s.get("aviso_encerramento", "Encerrando a sessão, senhor.")
    filtro = FiltroTranscricao(cfg)
    comandos = carregar_comandos(cfg)
    memoria = Memoria(cfg["servidor"].get("system_prompt", ""), int(s.get("max_trocas", 10)))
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

    def dizer(texto: str) -> None:
        print(f"\nJarvis: {texto}\n")
        if tela is not None:
            tela.mensagem("jarvis", texto)
            tela.estado("falando")
        if voz is not None:
            try:
                voz.falar(texto, ao_nivel=nivel_voz)  # bloqueia; a escuta está muda
            except Exception as e:
                print(f"  ⚠ Voz falhou: {e}. Seguindo só com texto.")
        fim_fala[0] = time.monotonic()

    if tela is not None:
        tela.limpar()
        tela.estado("falando")
        if cfg.get("tela", {}).get("abrir_janela", True):
            tela.abrir_janela()
    print("🟢 Sessão aberta: encerre com 'encerrar', duas palmas ou silêncio.")
    motivo = "interrompida"
    cpu_ini: float | None = None  # CPU do Chrome medida a partir da 1ª escuta (sem a abertura)
    t_janela = 0.0
    g = cfg["gravacao"]
    eco = float(s.get("eco_s", 0.4))
    # Aberto já mudo: o transitório de abertura do pw-record cai durante a saudação.
    mic = EscutaContinua(Microfone(cfg), float(s.get("fila_max_s", 2.0)))
    fim_transitorio = time.monotonic() + float(g["descartar_abertura_s"])
    try:
        dizer(saudacao(cfg))
        ultimo = time.monotonic()
        while True:
            if verboso and tela is not None and cpu_ini is None:
                cpu_ini, t_janela = tela.cpu_janela_s(), time.monotonic()
            if inatividade - (time.monotonic() - ultimo) <= 0:
                motivo = f"{inatividade:.0f} s sem fala"
                dizer(aviso_fim)
                break
            # Volta a ouvir: depois do eco da fala, do bipe (tocado com a escuta muda,
            # só avisa que pode falar) e do transitório de abertura, o que vier por último.
            aceitar_em = max(fim_fala[0] + eco, fim_transitorio)
            if s.get("bipe_ouvindo", True):
                tocar_bipe(cfg)
                aceitar_em = max(aceitar_em, time.monotonic() + float(g["descartar_apos_bipe_s"]))
            mic.ouvir(aceitar_em)
            restante = max(0.5, inatividade - (time.monotonic() - ultimo))
            if tela is not None:
                tela.estado("ouvindo", f"encerra em {restante:.0f} s sem fala")
            medidas: dict = {"ouvir_s": max(aceitar_em, time.monotonic()) - fim_fala[0]}
            print("🎙  Ouvindo…")
            det.reiniciar()
            wav = gravar_fala(cfg, mic, verboso, espera_fala_s=restante, detector=det,
                              ao_nivel=nivel_mic, medidas=medidas)
            mic.silenciar()  # STT, LLM e a resposta falada não entram na próxima gravação
            if wav is PALMAS:
                motivo = "duas palmas"
                dizer(aviso_fim)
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
            if recusa:
                print("  turno: filtrado")  # categoria sem o texto; o motivo só no -v
                if verboso:
                    print(f"  (ignorado: {recusa}; STT {medidas['stt_s']:.2f}s)")
                continue  # transcrição recusada não renova a inatividade
            print(f"  Você: {texto}")
            if tela is not None:
                tela.mensagem("voce", texto)
            if eh_encerramento(cfg, texto):
                print("  turno: encerra")
                motivo = "pedido"
                dizer(s.get("despedida", "Até logo, senhor."))
                break
            cmd = achar_comando(comandos, texto)  # comandos fixos ANTES do LLM
            pergunta_agenda = agenda.intencao(texto) if cmd is None else None
            if cmd is not None:
                print(f"  turno: comando {cmd.nome}")  # nome da tabela do config, não a fala
                try:
                    executar_comando(cmd)
                    medidas["t_resposta"] = time.monotonic()
                    dizer(cmd.resposta)
                except (RuntimeError, OSError) as e:
                    print(f"  ⚠ comando {cmd.nome} falhou: {e}")
                    dizer("Não consegui executar esse comando, senhor.")
            elif pergunta_agenda is not None:
                print("  turno: agenda")
                medidas["sem_llm"] = "agenda"
                if aulas is None:
                    resposta = ("Não encontrei a agenda, senhor. Crie o agenda.toml a partir "
                                "do agenda.exemplo.toml.")
                else:
                    fuso = cfg["servidor"].get("fuso") or "America/Manaus"
                    resposta = agenda.responder(pergunta_agenda, aulas, agora_no_fuso(fuso))
                medidas["t_resposta"] = time.monotonic()
                memoria.registrar(texto, resposta)  # o LLM vê a resposta nos turnos seguintes
                dizer(resposta)
            else:
                print("  turno: LLM")
                if tela is not None:
                    tela.estado("pensando")
                t0 = time.monotonic()
                resposta = conversar(cfg, texto, memoria.mensagens(texto, com_data(cfg, texto))).strip()
                medidas["llm_s"] = time.monotonic() - t0
                medidas["t_resposta"] = time.monotonic()
                if verboso:
                    print(f"  (chat {time.monotonic() - t0:.1f}s; "
                          f"{len(memoria.trocas)} trocas na memória)")
                memoria.registrar(texto, resposta)
                dizer(resposta or "Desculpe, senhor, não tenho resposta para isso.")
            if verboso:
                mostrar_turno(medidas, voz)
            ultimo = time.monotonic()
    finally:
        mic.fechar()
        if verboso and mic.perdidos_fila:
            print(f"  ({mic.perdidos_fila} blocos de áudio perdidos por fila cheia)")
        print(f"🔴 Sessão encerrada ({motivo}).")
        if tela is not None:
            tela.estado("encerrada", motivo)
            if cpu_ini is not None:
                cpu_fim, dur = tela.cpu_janela_s(), time.monotonic() - t_janela
                if cpu_fim is not None and dur > 1:
                    print(f"  (Chrome da tela: {100 * (cpu_fim - cpu_ini) / dur:.0f}% de um "
                          f"núcleo em média durante {dur:.0f} s)")
            time.sleep(1.5)  # deixa a página apagar suavemente antes de a janela fechar
            tela.fechar_janela()


def carregar_stt(cfg: dict, verboso: bool) -> None:
    """Carrega o Whisper local uma vez; se falhar, segue com o servidor."""
    global _TRANSCRITOR
    if cfg.get("stt", {}).get("backend", "servidor") != "local":
        if verboso:
            print("  STT: servidor (/v1/speech/transcribe)")
        return
    from stt_local import TranscritorLocal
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
                    tela_cheia=bool(t.get("tela_cheia", True)))
        tela.iniciar()
    except (OSError, ValueError) as e:
        print(f"⚠ Tela indisponível: {e}. Seguindo sem tela.")
        return None
    print(f"Tela da sessão em {tela.url}")
    return tela


def modo_escuta(cfg: dict, verboso: bool, voz: "Voz | None" = None,
                salvar_audio: bool = False, tela: "Tela | None" = None) -> None:
    det = DetectorPalmas(cfg)
    espera = float(cfg["palmas"]["espera_apos_ativar_s"])
    em_sessao = bool(cfg.get("sessao", {}).get("ativo", False))
    print(f"Escutando… bata duas palmas (limiar {det.limiar:.2f}). Ctrl+C para sair.")
    while True:
        try:
            # O mesmo Microfone serve para escutar as palmas, tocar o bipe e gravar a
            # fala; só é fechado antes das requisições HTTP (que levam segundos e
            # encheriam o pipe). `espera` (>= transitório de abertura) é descartado.
            with Microfone(cfg) as mic:
                mic.descartar(espera)
                det.reiniciar()
                proximo_medidor = 0.0
                while True:
                    t = mic.tempo
                    pico, _ = medir(mic.ler_bloco())
                    if verboso and t >= proximo_medidor:
                        barra = "#" * int(min(pico, 1.0) * 40)
                        print(f"\r  pico {pico:4.2f} |{barra:<40}|", end="", flush=True)
                        proximo_medidor = t + 0.2
                    if det.processar(pico, t):
                        break
                if verboso:
                    print()
                print("👏👏 Ativado!")
                if not em_sessao:  # modo antigo: duas palmas = uma pergunta
                    posicionar_apos_bipe(cfg, mic)
                    print("🎙  Fale agora (para sozinho após o silêncio)...")
                    wav = gravar_fala(cfg, mic, verboso)
        except (RuntimeError, OSError) as e:
            print(f"\n  Falha no microfone: {e}. Tentando de novo em 3 s (Ctrl+C para sair)...")
            time.sleep(3)
            continue
        if em_sessao:
            # O microfone de escuta já foi fechado; a sessão abre o seu e o mantém até o fim.
            try:
                executar_sessao(cfg, voz, tela, verboso, salvar_audio)
            except (RuntimeError, OSError) as e:
                print(f"  Erro na sessão: {e}")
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
        print("Escutando… (Ctrl+C para sair)")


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
    signal.signal(signal.SIGTERM, _sigterm)
    ap = argparse.ArgumentParser(description="Ativador por duas palmas para o OpenJarvis local.")
    ap.add_argument("--config", type=Path, default=CONFIG_PADRAO)
    ap.add_argument("--calibrar", action="store_true", help="mede ruído, palmas e fala")
    ap.add_argument("--salvar", action="store_true", help="com --calibrar, grava os valores no config")
    ap.add_argument("--testar-servidor", action="store_true", help="só verifica a API, sem microfone")
    ap.add_argument("--testar-voz", metavar="TEXTO",
                    help="só fala TEXTO com a voz configurada (sem microfone nem servidor)")
    ap.add_argument("--testar-stt", type=Path, metavar="WAV",
                    help="transcreve um WAV com o [stt] configurado (sem microfone)")
    ap.add_argument("--voz", metavar="NOME",
                    help="sobrepõe [voz] modelo (ex.: pt_BR-jeff-medium; precisa estar em voices/)")
    ap.add_argument("--tom", type=float, metavar="T",
                    help=f"sobrepõe [voz] tom ({TOM_MIN}–{TOM_MAX}; menor = mais grave)")
    ap.add_argument("--velocidade", type=float, metavar="V",
                    help="sobrepõe [voz] velocidade (length_scale; > 1 mais lento)")
    ap.add_argument("--sem-tela", action="store_true", help="modo sessão sem abrir a tela local")
    ap.add_argument("--salvar-audio", action="store_true",
                    help="salva cada WAV enviado ao servidor em debug_audio/ (para comparar_stt.py)")
    ap.add_argument("-v", "--verboso", action="store_true", help="mostra o medidor de volume")
    args = ap.parse_args()

    cfg = carregar_config(args.config)
    if args.testar_servidor:
        sys.exit(0 if testar_servidor(cfg) else 1)
    if args.testar_voz is not None:
        try:
            Voz(cfg, verboso=True, tom=args.tom, velocidade=args.velocidade,
                voz=args.voz).falar(args.testar_voz)
        except KeyboardInterrupt:
            print("\nEncerrado.")
        except Exception as e:
            sys.exit(f"Voz falhou: {e}")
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
            carregar_stt(cfg, args.verboso)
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
