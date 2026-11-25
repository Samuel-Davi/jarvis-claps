"""Interromper o Jarvis falando ou pensando (fase 2), com o microfone falso.
Sem pw-record, pw-play, STT nem LLM: a voz e o LLM são falsos e esperam o `parar`."""

import contextlib
import copy
import io
import os
import sys
import threading
import time
import tomllib
import unittest
import warnings
from pathlib import Path
from unittest import mock

import numpy as np

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import claps  # noqa: E402
from microfone_falso import MicrofoneFalso  # noqa: E402
from sessao import eh_parar  # noqa: E402

CFG = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8"))
TAXA = int(CFG["audio"]["taxa_hz"])
N = int(TAXA * CFG["audio"]["bloco_ms"] / 1000)
BLOCO_S = N / TAXA


def silencio():
    return np.zeros(N, dtype=np.float32)


def fala(amp=0.1):
    return (amp * np.sin(2 * np.pi * 300 * np.arange(N) / TAXA)).astype(np.float32)


def palma():
    b = np.zeros(N, dtype=np.float32)
    b[10:40] = 0.8
    return b


def alimentar(interruptor, blocos):
    """Passa os blocos e devolve (motivo, índice do bloco que interrompeu)."""
    for i, b in enumerate(blocos):
        motivo = interruptor.processar(b, i * BLOCO_S)
        if motivo:
            return motivo, i
    return None, None


class TestInterruptor(unittest.TestCase):
    def novo(self, voz=True):
        return claps.Interruptor(CFG, voz, TAXA, N)

    def test_voz_sustentada_interrompe(self):
        blocos = [silencio()] * 20 + [fala()] * 40
        motivo, i = alimentar(self.novo(), blocos)
        self.assertEqual(motivo, "voz")
        self.assertLess((i - 20) * BLOCO_S, 0.6)  # ~voz_min_s + suavização

    def test_voz_curta_ou_baixa_nao_interrompe(self):
        curta = [silencio()] * 20 + [fala()] * 8 + [silencio()] * 30   # 160 ms
        baixa = [silencio()] * 20 + [fala(0.03)] * 60                   # RMS ~0,02
        self.assertEqual(alimentar(self.novo(), curta), (None, None))
        self.assertEqual(alimentar(self.novo(), baixa), (None, None))

    def test_sem_fone_voz_nao_conta(self):
        self.assertEqual(alimentar(self.novo(voz=False), [fala()] * 80), (None, None))

    def test_duas_palmas(self):
        blocos = [silencio()] * 20 + [palma()] + [silencio()] * 20 + [palma()] + [silencio()] * 5
        self.assertEqual(alimentar(self.novo(voz=False), blocos)[0], "palmas")

    def test_inicio_ignorado(self):
        it = self.novo()
        # voz logo no começo (eco do início da fala do Jarvis): os primeiros 0,3 s não contam
        blocos = [fala()] * 15 + [silencio()] * 30
        self.assertEqual(alimentar(it, blocos), (None, None))


class TestEscutaVigiando(unittest.TestCase):
    def test_voz_interrompe_e_guarda_o_comeco(self):
        cfg = copy.deepcopy(CFG)
        mic = claps.EscutaContinua(MicrofoneFalso(cfg, silencio_s=0.5, fala_s=1.0, ritmo=0.05), 2.0)
        try:
            mic.vigiar(claps.Interruptor(cfg, True, mic.taxa, mic.amostras_bloco), 0.6)
            self.assertTrue(mic.interrompido.wait(5))
            self.assertEqual(mic.parar_vigia(), "voz")
            # a fila já tem a fala guardada de antes da interrupção
            # (os 0,6 s guardados começam no silêncio de antes da fala)
            guardados = [claps.medir(mic.ler_bloco())[1] for _ in range(30)]
            self.assertTrue(any(r > 0.05 for r in guardados), guardados)
        finally:
            mic.fechar()

    def test_parar_vigia_sem_interrupcao(self):
        cfg = copy.deepcopy(CFG)
        mic = claps.EscutaContinua(MicrofoneFalso(cfg, fala_s=0, ritmo=0.05), 2.0)
        try:
            mic.vigiar(claps.Interruptor(cfg, True, mic.taxa, mic.amostras_bloco))
            self.assertFalse(mic.interrompido.wait(0.3))
            self.assertIsNone(mic.parar_vigia())
        finally:
            mic.fechar()


class VozFalsa:
    """Fala 'durante' até `dur` s; para quando `parar` é setado."""

    def __init__(self, dur=3.0):
        self.dur, self.interrompidas, self.falas = dur, 0, []
        self.ultima_medida = None

    def falar(self, texto, ao_nivel=None, parar=None):
        self.falas.append(texto)
        longo = texto.startswith("Resposta")
        if parar is not None and longo and parar.wait(self.dur):
            self.interrompidas += 1
            return True
        return False


def rodar(cfg, falas, voz, conversar_s=0.0):
    cfg = copy.deepcopy(cfg)
    cfg["gravacao"]["descartar_abertura_s"] = 0.1
    restantes, ao_llm = list(falas), []

    def transcrever(_c, _w):
        return {"text": restantes.pop(0) if restantes else "tchau", "language": "pt",
                "confidence": 1.0}

    def conversar(_c, texto, _m=None, ferramentas=None, **_kw):
        ao_llm.append(texto)
        time.sleep(conversar_s)
        return "Resposta longa do modelo."

    saida = io.StringIO()
    with mock.patch.object(claps, "Microfone",
                           lambda c: MicrofoneFalso(c, silencio_s=1.0, fala_s=0.8, ritmo=0.05)), \
            mock.patch.object(claps, "tocar_bipe", lambda c: None), \
            mock.patch.object(claps, "transcrever", transcrever), \
            mock.patch.object(claps, "conversar", conversar), \
            mock.patch.object(claps, "fone_conectado", lambda: True), \
            contextlib.redirect_stdout(saida):
        claps.executar_sessao(cfg, voz=voz, tela=None)
    return saida.getvalue(), ao_llm


class TestSessaoInterrompida(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def test_interrompe_a_fala_e_atende_o_novo_pedido(self):
        voz = VozFalsa()
        saida, ao_llm = rodar(CFG, ["me explica a história do Brasil", "quanto é 2 mais 2"], voz)
        self.assertEqual(voz.interrompidas, 1)
        self.assertIn("✋ interrompido (voz, falando)", saida)
        self.assertEqual(ao_llm, ["me explica a história do Brasil"])
        self.assertIn("turno: conta", saida)  # o pedido gravado depois da interrupção

    def test_interrompe_pensando(self):
        saida, ao_llm = rodar(CFG, ["pergunta demorada", "para", "tchau"], VozFalsa(),
                              conversar_s=3.0)
        self.assertIn("✋ interrompido (voz, pensando)", saida)
        self.assertNotIn("Jarvis: Resposta longa", saida)  # a resposta atrasada é descartada
        self.assertIn("turno: parar", saida)
        self.assertIn("Sessão encerrada (pedido)", saida)

    def test_desligado_nao_interrompe(self):
        cfg = copy.deepcopy(CFG)
        cfg["interrupcao"]["ativo"] = False
        voz = VozFalsa(dur=0.2)
        saida, _ = rodar(cfg, ["pergunta", "tchau"], voz)
        self.assertEqual(voz.interrompidas, 0)
        self.assertNotIn("✋", saida)


class TestParar(unittest.TestCase):
    def test_frases(self):
        for t in ("Para!", "Jarvis, chega", "Espera aí", "pera", "ok, para"):
            self.assertTrue(eh_parar(t), t)
        for t in ("para onde vamos", "pode parar", "chega de chuva", "abre o terminal"):
            self.assertFalse(eh_parar(t), t)


@unittest.skipUnless((PASTA / "voices").is_dir(), "sem as vozes do Piper (voices/)")
class TestVozInterrompida(unittest.TestCase):
    """Piper de verdade; o pw-play é trocado por um processo que não lê o pipe (nada toca):
    a escrita bloqueia quando o pipe enche, e a interrupção precisa destravá-la."""

    def test_parar_encerra_o_player(self):
        real = claps.subprocess.Popen

        def popen(argv, *a, **kw):
            if argv and argv[0] == "pw-play":
                argv = ["sleep", "30"]
            return real(argv, *a, **kw)

        voz = claps.carregar_voz(CFG, verboso=False)
        if voz is None:
            self.skipTest("[voz] desligada")
        parar = threading.Event()
        threading.Timer(0.5, parar.set).start()
        t0 = time.monotonic()
        with mock.patch.object(claps.subprocess, "Popen", popen):
            interrompida = voz.falar("Esta é uma frase longa para encher o pipe do player. " * 8,
                                     parar=parar)
        self.assertTrue(interrompida)
        self.assertLess(time.monotonic() - t0, 3.0)
        self.assertTrue(voz.ultima_medida["interrompida"])


if __name__ == "__main__":
    unittest.main()
