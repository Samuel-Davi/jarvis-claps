"""gravar_fala com o microfone falso (sem áudio real).

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import sys
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from microfone_falso import MicrofoneFalso  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))


class TestGravarFala(unittest.TestCase):
    def test_limite_antes_da_fala_retorna_none(self):
        # Na sessão a espera (inatividade restante, até 20 s) passa de max_gravacao_s (15 s):
        # antes, o limite chegava sem nenhum bloco de fala e np.concatenate([]) quebrava.
        cfg = copy.deepcopy(CFG)
        cfg["gravacao"]["max_gravacao_s"] = 15.0  # o teste não depende do valor do config
        with MicrofoneFalso(cfg, fala_s=0) as mic:
            wav = claps.gravar_fala(cfg, mic, espera_fala_s=20.0)
        self.assertIsNone(wav)
        self.assertLess(mic.tempo, 20.0)  # parou no limite de gravação, não na espera

    def test_fala_vira_wav(self):
        cfg = copy.deepcopy(CFG)
        medidas: dict = {}
        with MicrofoneFalso(cfg, silencio_s=1.0, fala_s=0.6) as mic:
            wav = claps.gravar_fala(cfg, mic, medidas=medidas)
        self.assertIsInstance(wav, bytes)
        self.assertTrue(wav.startswith(b"RIFF"))
        self.assertEqual(medidas["motivo"], "silêncio")


if __name__ == "__main__":
    unittest.main()
