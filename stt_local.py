"""Transcrição local com faster-whisper ([stt] backend = "local").

O modelo é carregado uma vez e o WAV é transcrito em memória: o faster-whisper
aceita um array numpy float32 mono a 16 kHz, então nada vai para o disco. O
initial_prompt vem de um arquivo de vocabulário (um termo por linha).
"""

from __future__ import annotations

import io
import time
import wave
from pathlib import Path

import numpy as np

TAXA_WHISPER = 16000


def carregar_vocabulario(caminho: Path) -> list[str]:
    """Um termo por linha; linhas vazias e começando com # são ignoradas."""
    if not caminho.is_file():
        return []
    termos = (linha.strip() for linha in caminho.read_text(encoding="utf-8").splitlines())
    return [t for t in termos if t and not t.startswith("#")]


class TranscritorLocal:
    def __init__(self, cfg: dict, pasta: Path, verboso: bool = False):
        st = cfg["stt"]
        try:
            from faster_whisper import WhisperModel
        except ImportError as e:
            raise RuntimeError(f"faster-whisper não está instalado no venv ({e})") from None
        modelo = st.get("modelo", "small")
        device = st.get("device", "cpu")
        compute = st.get("compute_type", "int8")
        self.idioma = st.get("idioma", "pt") or None  # vazio = detecção automática
        self.beam_size = int(st.get("beam_size", 5))
        threads = int(st.get("cpu_threads", 0))  # 0 = padrão do faster-whisper (4)
        termos = carregar_vocabulario(pasta / st.get("vocabulario", "vocabulario.txt"))
        self.prompt = ", ".join(termos) or None
        t0 = time.monotonic()
        try:
            self.modelo = WhisperModel(modelo, device=device, compute_type=compute, cpu_threads=threads,
                                       local_files_only=not st.get("permitir_download", False))
        except Exception as e:  # fora do cache, compute_type inválido, CUDA ausente...
            raise RuntimeError(f"não consegui carregar o Whisper {modelo!r} ({device}/{compute}): "
                               f"{str(e).splitlines()[0][:200]}") from None
        self.carga_s = time.monotonic() - t0
        if verboso:
            vocab = f"{len(termos)} termo(s)" if termos else "nenhum"
            print(f"  STT local: {modelo}/{device}/{compute}, {threads or 4} threads, beam {self.beam_size}, "
                  f"carregado em {self.carga_s:.1f}s; "
                  f"idioma {self.idioma or 'auto'}; vocabulário: {vocab}")
        if st.get("aquecer", True):
            # A 1ª transcrição inicializa o backend e é ~2x mais lenta; faça isso agora,
            # com 1 s de silêncio, para a primeira fala de verdade não esperar.
            t0 = time.monotonic()
            try:
                segmentos, _ = self.modelo.transcribe(np.zeros(TAXA_WHISPER, dtype=np.float32),
                                                      language=self.idioma, beam_size=self.beam_size)
                list(segmentos)
            except Exception as e:
                raise RuntimeError(f"o Whisper carregou, mas falhou no aquecimento: {e}") from None
            if verboso:
                print(f"  STT local: aquecido em {time.monotonic() - t0:.1f}s")

    def transcrever(self, wav: bytes) -> dict:
        """Mesmo formato da rota do servidor: text, language, confidence, duration_seconds."""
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
                                                     initial_prompt=self.prompt)
            texto = "".join(s.text for s in segmentos).strip()  # o generator roda aqui
        except Exception as e:
            raise RuntimeError(f"transcrição local falhou: {e}") from None
        return {"text": texto, "language": info.language,
                "confidence": info.language_probability,  # probabilidade do idioma, como no servidor
                "duration_seconds": info.duration}
