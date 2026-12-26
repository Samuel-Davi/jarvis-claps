import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from jarvis_claps.integracoes.tela import canto_superior_direito  # noqa: E402

XRANDR = """Screen 0: minimum 16 x 16, current 3840 x 1080, maximum 32767 x 32767
HDMI-1 connected primary 1920x1080+1920+0 (normal left inverted right x axis y axis) 480mm x 260mm
eDP-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 340mm x 190mm
"""


class TestCantoSuperiorDireito(unittest.TestCase):
    def test_usa_o_monitor_principal(self):
        self.assertEqual(canto_superior_direito(XRANDR, 360), (3840 - 360 - 16, 16))

    def test_sem_principal_usa_o_primeiro(self):
        saida = "eDP-1 connected 1920x1080+0+0 (normal) 340mm x 190mm\n"
        self.assertEqual(canto_superior_direito(saida, 360), (1920 - 360 - 16, 16))

    def test_sem_monitor_devolve_none(self):
        self.assertIsNone(canto_superior_direito("HDMI-1 disconnected\n", 360))


if __name__ == "__main__":
    unittest.main()
