"""Testes do helper `trocar` (tests/microfone_falso.py)."""
import sys
import types
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "src"))
sys.path.insert(0, str(RAIZ / "tests"))

from jarvis_claps import cli as claps  # noqa: E402
from microfone_falso import trocar  # noqa: E402


class TrocarTest(unittest.TestCase):
    def setUp(self):
        self.falso = types.ModuleType("modulo_falso_trocar")
        self.falso.__file__ = str(RAIZ / "src" / "jarvis_claps" / "modulo_falso_trocar.py")
        sys.modules["modulo_falso_trocar"] = self.falso

    def tearDown(self):
        sys.modules.pop("modulo_falso_trocar", None)

    def test_troca_e_restaura(self):
        original = claps.transcrever
        self.falso.transcrever = original  # mesmo objeto: também é trocado
        with trocar("transcrever", return_value="x") as m:
            self.assertIs(claps.transcrever, m)
            self.assertIs(self.falso.transcrever, m)
        self.assertIs(claps.transcrever, original)
        self.assertIs(self.falso.transcrever, original)

    def test_valor_explicito(self):
        original = claps.transcrever
        with trocar("transcrever", lambda *a, **k: "ok"):
            self.assertEqual(claps.transcrever(), "ok")
        self.assertIs(claps.transcrever, original)

    def test_homonimo_de_outro_objeto_nao_e_trocado(self):
        outro = lambda: "outro"  # noqa: E731
        self.falso.transcrever = outro
        with trocar("transcrever") as m:
            self.assertIs(claps.transcrever, m)
            self.assertIs(self.falso.transcrever, outro)

    def test_nome_inexistente(self):
        with self.assertRaises(AttributeError):
            with trocar("nome_que_nao_existe_xyz"):
                pass


if __name__ == "__main__":
    unittest.main()
