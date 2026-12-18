"""Áudio de entrada (PipeWire): microfone, escuta contínua, bipe e captura de fala."""

from __future__ import annotations

import sys
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:  # módulos irmãos, mesmo com python -I
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import copy
import io
import json
import math
import os
import statistics
import subprocess
import threading
import time
import wave
from collections import deque
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING

import numpy as np

from configuracao import PASTA  # noqa: E402

if TYPE_CHECKING:  # só para as anotações; palmas importa microfone
    from palmas import DetectorPalmas, Interruptor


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

    def transferir(self) -> "Microfone":
        """Passa o pw-record aberto a um novo dono (a sessão), sem reabrir nem transitório.
        Este objeto fica fechado: o `with` que o abriu não derruba o processo ao sair."""
        novo = copy.copy(self)
        self.proc = None
        return novo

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

    def __init__(self, mic: "Microfone", fila_max_s: float = 2.0, *, aberto: bool = False):
        """Com `aberto`, `mic` já está gravando (Microfone.transferir) e não é reaberto."""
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
        if not aberto:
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
