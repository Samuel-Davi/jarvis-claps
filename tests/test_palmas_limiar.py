"""Limiar das palmas no microfone interno (sem fone) e os picos de cada ativação no log.
Sem microfone: só o DetectorPalmas e objetos com os atributos do Microfone."""

import copy
import sys
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.audio.palmas import DetectorPalmas, Interruptor, limiar_palmas  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
INTERNO = "alsa_input.interno"


def cfg_com(limiar_sem_fone=None):
    cfg = copy.deepcopy(CFG)
    cfg["palmas"]["limiar"] = 0.25
    cfg["palmas"].pop("limiar_sem_fone", None)
    if limiar_sem_fone is not None:
        cfg["palmas"]["limiar_sem_fone"] = limiar_sem_fone
    return cfg


def mic(alvo):
    return SimpleNamespace(sem_fone=INTERNO, alvo=alvo)


class TestLimiarPalmas(unittest.TestCase):
    def test_microfone_interno_usa_limiar_sem_fone(self):
        self.assertEqual(limiar_palmas(cfg_com(0.5), mic(INTERNO)), 0.5)

    def test_fone_usa_limiar_normal(self):
        self.assertEqual(limiar_palmas(cfg_com(0.5), mic("")), 0.25)

    def test_dispositivo_fixo_usa_limiar_normal(self):
        self.assertEqual(limiar_palmas(cfg_com(0.5), mic("outro.no")), 0.25)

    def test_sem_chave_usa_limiar_normal(self):
        self.assertEqual(limiar_palmas(cfg_com(), mic(INTERNO)), 0.25)

    def test_sem_microfone_usa_limiar_normal(self):
        self.assertEqual(limiar_palmas(cfg_com(0.5), None), 0.25)

    def test_config_do_repositorio_tem_limiar_sem_fone_maior(self):
        self.assertGreater(CFG["palmas"]["limiar_sem_fone"], CFG["palmas"]["limiar"])

    def test_interruptor_recebe_o_limiar(self):
        it = Interruptor(cfg_com(), True, 16000, 320, limiar_palmas=0.5)
        if it.palmas is not None:
            self.assertEqual(it.palmas.limiar, 0.5)


def tocar(det, picos_por_palma, intervalo=0.5, bloco=0.02):
    """Cada palma = um bloco no pico dado e depois silêncio. Retorna se detectou."""
    t, achou = 0.0, False
    for p in picos_por_palma:
        achou = det.processar(p, t) or achou
        t += bloco
        achou = det.processar(0.0, t) or achou
        t += intervalo
    return achou


class TestPicosNoLog(unittest.TestCase):
    def test_guarda_os_dois_picos(self):
        det = DetectorPalmas(cfg_com())
        self.assertTrue(tocar(det, [0.31, 0.28]))
        self.assertEqual(det.picos, (0.31, 0.28))

    def test_abaixo_do_limiar_interno_nao_dispara(self):
        det = DetectorPalmas(cfg_com())
        det.limiar = 0.5
        self.assertFalse(tocar(det, [0.31, 0.28]))
        self.assertIsNone(det.picos)

    def test_maior_bloco_da_palma_conta(self):
        det = DetectorPalmas(cfg_com())
        t = 0.0
        for p in (0.3, 0.6, 0.0):  # 1ª palma em dois blocos (40 ms < duracao_max)
            det.processar(p, t)
            t += 0.02
        t += 0.5
        det.processar(0.4, t)
        self.assertTrue(det.processar(0.0, t + 0.02))
        self.assertEqual(det.picos, (0.6, 0.4))


if __name__ == "__main__":
    unittest.main()
