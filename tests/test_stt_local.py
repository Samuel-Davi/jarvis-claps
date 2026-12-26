"""Reserva do STT local: GPU falha ao carregar ou ao transcrever -> modelo da CPU.
Sem modelo real: o WhisperModel é trocado por um falso."""

import io
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.audio import stt_local  # noqa: E402


class _Info:
    language, language_probability, duration = "pt", 1.0, 1.0


class _Seg:
    text = " ok"


def _wav() -> bytes:
    b = io.BytesIO()
    with wave.open(b, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(16000)
        w.writeframes(b"\0" * 3200)
    return b.getvalue()


class _Falso:
    """Falha no cuda conforme `falhar` ('carga' ou 'transcricao')."""
    falhar = "carga"
    criados: list = []

    def __init__(self, modelo, device, **kw):
        if device == "cuda" and self.falhar == "carga":
            raise RuntimeError("CUDA failed with error out of memory")
        self.device = device
        _Falso.criados.append((modelo, device))

    def transcribe(self, audio, **kw):
        if self.device == "cuda" and self.falhar == "transcricao" and kw.get("initial_prompt", 0) != 0:
            raise RuntimeError("CUDA failed with error out of memory")
        return iter([_Seg()]), _Info()


CFG = {"stt": {"modelo": "large-v3-turbo", "device": "cuda", "compute_type": "int8_float16",
               "aquecer": False, "vocabulario": "nao-existe.txt",
               "reserva": {"modelo": "small", "device": "cpu", "compute_type": "int8"}}}


class TestReserva(unittest.TestCase):
    def setUp(self):
        _Falso.criados = []
        self.p = mock.patch("faster_whisper.WhisperModel", _Falso)
        self.p.start()
        self.libs = mock.patch.object(stt_local, "carregar_libs_cuda", return_value=0)
        self.libs.start()

    def tearDown(self):
        self.p.stop()
        self.libs.stop()

    def test_gpu_falha_na_carga(self):
        _Falso.falhar = "carga"
        t = stt_local.TranscritorLocal(CFG, PASTA)
        self.assertEqual(t.atual, ("small", "cpu", "int8"))
        self.assertEqual(t.transcrever(_wav())["text"], "ok")

    def test_gpu_falha_na_transcricao(self):
        _Falso.falhar = "transcricao"
        t = stt_local.TranscritorLocal(CFG, PASTA)
        self.assertEqual(t.atual[1], "cuda")
        self.assertEqual(t.transcrever(_wav())["text"], "ok")
        self.assertEqual(t.atual, ("small", "cpu", "int8"))
        self.assertEqual(_Falso.criados, [("large-v3-turbo", "cuda"), ("small", "cpu")])

    def test_sem_reserva_repassa_o_erro(self):
        _Falso.falhar = "carga"
        cfg = {"stt": {k: v for k, v in CFG["stt"].items() if k != "reserva"}}
        with self.assertRaises(RuntimeError):
            stt_local.TranscritorLocal(cfg, PASTA)


if __name__ == "__main__":
    unittest.main()
