"""Transcrição local com faster-whisper ([stt] backend = "local").

O modelo é carregado uma vez e o WAV é transcrito em memória: o faster-whisper
aceita um array numpy float32 mono a 16 kHz, então nada vai para o disco. O
initial_prompt vem de um arquivo de vocabulário (um termo por linha).

Com device = "cuda", as bibliotecas CUDA 12 / cuDNN 9 vêm dos pacotes pip
nvidia-cublas-cu12 e nvidia-cudnn-cu12 do venv (requirements-stt-cuda.txt) e são
carregadas aqui, sem LD_LIBRARY_PATH. Se a GPU falhar (sem memória, sem driver), ao
carregar ou ao transcrever, o transcritor passa para [stt] reserva (CPU).
"""

from __future__ import annotations

import ctypes
import io
import time
import wave
from pathlib import Path

import numpy as np

TAXA_WHISPER = 16000
_LIBS_CUDA_OK = False


def carregar_vocabulario(caminho: Path) -> list[str]:
    """Um termo por linha; linhas vazias e começando com # são ignoradas."""
    if not caminho.is_file():
        return []
    termos = (linha.strip() for linha in caminho.read_text(encoding="utf-8").splitlines())
    return [t for t in termos if t and not t.startswith("#")]


def carregar_libs_cuda() -> int:
    """Carrega (RTLD_GLOBAL) o cuBLAS e o cuDNN dos pacotes nvidia-* do venv.

    O ctranslate2 abre libcublas.so.12 / libcudnn*.so.9 pelo nome; com elas já
    carregadas no processo, ele as encontra. Devolve quantas foram carregadas.
    """
    global _LIBS_CUDA_OK
    try:
        import nvidia  # pacote de namespace dos wheels nvidia-*-cu12
    except ImportError:
        return 0
    libs: list[Path] = []
    for base in map(Path, nvidia.__path__):
        for sub in ("cublas", "cudnn"):
            libs += sorted((base / sub / "lib").glob("lib*.so.*"))
    # As do cuDNN dependem umas das outras: repete até não carregar mais nenhuma.
    faltam, carregadas = libs, 0
    while faltam:
        resto = []
        for lib in faltam:
            try:
                ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
                carregadas += 1
            except OSError:
                resto.append(lib)
        if len(resto) == len(faltam):
            break
        faltam = resto
    _LIBS_CUDA_OK = carregadas > 0
    return carregadas


class TranscritorLocal:
    def __init__(self, cfg: dict, pasta: Path, verboso: bool = False):
        st = cfg["stt"]
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError(f"faster-whisper não está instalado no venv ({e})") from None
        self._WhisperModel = WhisperModel
        self._st = st
        self.verboso = verboso
        self.idioma = st.get("idioma", "pt") or None  # vazio = detecção automática
        self.beam_size = int(st.get("beam_size", 5))
        self.vad = bool(st.get("vad", True))
        termos = carregar_vocabulario(pasta / st.get("vocabulario", "vocabulario.txt"))
        self.prompt = ", ".join(termos) or None
        self.vocab = f"{len(termos)} termo(s)" if termos else "nenhum"
        principal = (st.get("modelo", "small"), st.get("device", "cpu"), st.get("compute_type", "int8"))
        r = st.get("reserva") or {}
        self.reserva = ((r.get("modelo", "small"), r.get("device", "cpu"), r.get("compute_type", "int8"))
                        if r else None)
        try:
            self._carregar(*principal)
        except RuntimeError as e:
            if self.reserva is None or self.reserva == principal:
                raise
            print(f"  ⚠ STT local: {e}; usando a reserva {'/'.join(self.reserva)}")
            self._carregar(*self.reserva)

    def _carregar(self, modelo: str, device: str, compute: str) -> None:
        threads = int(self._st.get("cpu_threads", 0))  # 0 = padrão do faster-whisper (4)
        if device == "cuda" and not _LIBS_CUDA_OK:
            carregar_libs_cuda()
        t0 = time.monotonic()
        try:
            self.modelo = self._WhisperModel(
                modelo, device=device, compute_type=compute, cpu_threads=threads,
                local_files_only=not self._st.get("permitir_download", False))
        except Exception as e:  # fora do cache, compute_type inválido, CUDA ausente, sem memória...
            raise RuntimeError(f"não consegui carregar o Whisper {modelo!r} ({device}/{compute}): "
                               f"{str(e).splitlines()[0][:200]}") from None
        self.atual = (modelo, device, compute)
        self.carga_s = time.monotonic() - t0
        if self.verboso:
            nucleos = f", {threads or 4} threads" if device == "cpu" else ""
            print(f"  STT local: {modelo}/{device}/{compute}{nucleos}, beam {self.beam_size}, "
                  f"VAD {'sim' if self.vad else 'não'}, carregado em {self.carga_s:.1f}s; "
                  f"idioma {self.idioma or 'auto'}; vocabulário: {self.vocab}")
        if self._st.get("aquecer", True):
            # A 1ª transcrição inicializa o backend e é ~2x mais lenta; faça isso agora,
            # com 1 s de silêncio, para a primeira fala de verdade não esperar.
            t0 = time.monotonic()
            try:
                segmentos, _ = self.modelo.transcribe(np.zeros(TAXA_WHISPER, dtype=np.float32),
                                                      language=self.idioma, beam_size=self.beam_size)
                list(segmentos)
            except Exception as e:
                raise RuntimeError(f"o Whisper carregou, mas falhou no aquecimento: "
                                   f"{str(e).splitlines()[0][:200]}") from None
            if self.verboso:
                print(f"  STT local: aquecido em {time.monotonic() - t0:.1f}s")

    def transcrever(self, wav: bytes) -> dict:
        """Mesmo formato da rota do servidor: text, language, confidence, duration_seconds."""
        try:
            return self._transcrever(wav)
        except RuntimeError as e:
            # GPU sem memória no meio da sessão: passa para a reserva e tenta de novo, uma vez.
            if self.reserva is None or self.atual == self.reserva or self.atual[1] != "cuda":
                raise
            print(f"  ⚠ {e}; passando para a reserva {'/'.join(self.reserva)}")
            del self.modelo
            self._carregar(*self.reserva)
            return self._transcrever(wav)

    def _transcrever(self, wav: bytes) -> dict:
        try:
            with wave.open(io.BytesIO(wav), "rb") as w:
                taxa, canais, largura = w.getframerate(), w.getnchannels(), w.getsampwidth()
                pcm = w.readframes(w.getnframes())
            if taxa == TAXA_WHISPER and canais == 1 and largura == 2:
                audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
            else:
                audio = io.BytesIO(wav)  # o faster-whisper decodifica e reamostra em memória (PyAV)
            segmentos, info = self.modelo.transcribe(audio, language=self.idioma,
                                                     beam_size=self.beam_size,
                                                     initial_prompt=self.prompt,
                                                     vad_filter=self.vad,
                                                     # cada fala é independente: um erro não
                                                     # contamina o resto da transcrição
                                                     condition_on_previous_text=False)
            segmentos = list(segmentos)  # o generator (a transcrição) roda aqui
            texto = "".join(s.text for s in segmentos).strip()
        except Exception as e:
            raise RuntimeError(f"transcrição local falhou: {e}") from None
        # Confiança do texto: média do avg_logprob dos trechos, pesada pela duração.
        # Fala real medida (14 WAVs, turbo): -0,29 a -0,51; [filtro] min_logprob dá a folga.
        pesos = [(s.avg_logprob, max(s.end - s.start, 0.01)) for s in segmentos
                 if getattr(s, "avg_logprob", None) is not None]
        logprob = (sum(lp * d for lp, d in pesos) / sum(d for _, d in pesos)) if pesos else None
        return {"text": texto, "language": info.language, "logprob": logprob,
                "confidence": info.language_probability,  # probabilidade do idioma, como no servidor
                "duration_seconds": info.duration}
