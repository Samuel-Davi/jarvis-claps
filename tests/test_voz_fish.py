"""Fish Audio com reserva no Piper: HTTP falso, pw-play trocado por um descarte (nada toca)."""

import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import numpy as np

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.audio import voz_fish  # noqa: E402

CFG = {"sample_rate": 24000, "reference_id": "voz123", "reverificar_h": 6,
       "pausa_falha_s": 300}


class Resposta(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def erro_http(codigo):
    return urllib.error.HTTPError(voz_fish.API, codigo, "x", {}, io.BytesIO(b"{}"))


class Relogio:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def fish(abrir, relogio=None, cfg=CFG):
    return voz_fish.FishTTS(cfg, "chave-falsa", abrir=abrir, relogio=relogio or Relogio())


class TestFishTTS(unittest.TestCase):
    def test_pedido_sem_vazar_chave_e_corpo(self):
        pedidos = []

        def abrir(req, timeout):
            pedidos.append((req, timeout))
            return Resposta(b"")

        f = fish(abrir, cfg={**CFG, "velocidade": 1.1})
        f.abrir("Olá, senhor.")
        req, timeout = pedidos[0]
        self.assertEqual(req.full_url, "https://api.fish.audio/v1/tts")
        self.assertEqual(req.get_header("Authorization"), "Bearer chave-falsa")
        self.assertEqual(req.get_header("Model"), "s2.1-pro")
        corpo = json.loads(req.data)
        self.assertEqual(corpo["format"], "pcm")
        self.assertEqual(corpo["sample_rate"], 24000)
        self.assertEqual(corpo["reference_id"], "voz123")
        self.assertEqual(corpo["prosody"], {"speed": 1.1})
        self.assertEqual(timeout, 5.0)

    def test_402_pausa_e_volta_depois(self):
        rel = Relogio()
        f = fish(mock.Mock(side_effect=erro_http(402)), rel)
        with mock.patch("builtins.print"), self.assertRaises(voz_fish.SemFish):
            f.abrir("oi")
        self.assertFalse(f.disponivel())
        rel.t += 6 * 3600 - 1
        self.assertFalse(f.disponivel())
        rel.t += 2
        self.assertTrue(f.disponivel())

    def test_chave_errada_desliga(self):
        f = fish(mock.Mock(side_effect=erro_http(401)))
        with mock.patch("builtins.print"), self.assertRaises(voz_fish.SemFish):
            f.abrir("oi")
        self.assertTrue(f.desligado)
        self.assertFalse(f.disponivel())

    def test_rede_e_5xx_pausam_pouco(self):
        for erro in (urllib.error.URLError("sem rede"), TimeoutError(), erro_http(503)):
            rel = Relogio()
            f = fish(mock.Mock(side_effect=erro), rel)
            with mock.patch("builtins.print"), self.assertRaises(voz_fish.SemFish):
                f.abrir("oi")
            self.assertFalse(f.desligado)
            rel.t += 301
            self.assertTrue(f.disponivel())

    def test_blocos_alinha_bytes_e_converte(self):
        pcm = np.array([0, 16384, -16384, 32767] * 3000, dtype="<i2").tobytes() + b"\x01"
        f = fish(mock.Mock())
        resp = Resposta(pcm)
        blocos = list(f.blocos(resp))
        self.assertTrue(resp.closed)
        juntos = b"".join(b for _, b in blocos)
        self.assertEqual(juntos, pcm[:-1])  # byte solto no fim é descartado
        self.assertAlmostEqual(float(blocos[0][0][1]), 0.5)
        self.assertTrue(all(len(b) % 2 == 0 for _, b in blocos))

    def test_credito(self):
        f = fish(lambda req, timeout: Resposta(json.dumps({"credit": "12.5"}).encode()))
        self.assertEqual(f.credito(), "12.5")

    def test_cliente_precisa_de_ativo_e_chave(self):
        with mock.patch.object(voz_fish, "chave", return_value=""), \
                mock.patch("builtins.print"):
            self.assertIsNone(voz_fish.cliente({"fish": {"ativo": True}}, PASTA))
        with mock.patch.object(voz_fish, "chave", return_value="k"):
            self.assertIsNone(voz_fish.cliente({"fish": {"ativo": False}}, PASTA))
            self.assertIsInstance(voz_fish.cliente({"fish": {"ativo": True}}, PASTA),
                                  voz_fish.FishTTS)


class LocalFalsa(claps.Voz):
    """Voz sem Piper: falar() só registra; _tocar() é o real (com pw-play trocado)."""

    def __init__(self):
        self.verboso, self.ultima_medida, self.falas = False, None, []

    def falar(self, texto, ao_nivel=None, parar=None):
        self.falas.append(texto)
        self.ultima_medida = {"audio_s": 1.0, "interrompida": False}
        return False


def popen_descarte(real):
    def popen(argv, *a, **kw):
        if argv and argv[0] == "pw-play":
            argv = ["sh", "-c", "cat > /dev/null"]
        return real(argv, *a, **kw)
    return popen


class TestVozComReserva(unittest.TestCase):
    def falar(self, abrir, texto="Bom dia, senhor."):
        local = LocalFalsa()
        voz = claps.VozComReserva(fish(abrir), local)
        with mock.patch.object(claps.subprocess, "Popen", popen_descarte(claps.subprocess.Popen)), \
                mock.patch("builtins.print"):
            voz.falar(texto)
        return voz, local

    def test_fish_fala_e_piper_fica_quieto(self):
        pcm = np.zeros(24000, dtype="<i2").tobytes()  # 1 s
        voz, local = self.falar(lambda req, timeout: Resposta(pcm))
        self.assertEqual(local.falas, [])
        self.assertAlmostEqual(voz.ultima_medida["audio_s"], 1.0)

    def test_sem_credito_cai_no_piper_e_nao_insiste(self):
        abrir = mock.Mock(side_effect=erro_http(402))
        local = LocalFalsa()
        voz = claps.VozComReserva(fish(abrir), local)
        with mock.patch("builtins.print"):
            voz.falar("Primeira.")
            voz.falar("Segunda.")
        self.assertEqual(local.falas, ["Primeira.", "Segunda."])
        self.assertEqual(abrir.call_count, 1)  # na pausa, nem tenta o Fish

    def test_resposta_vazia_cai_no_piper(self):
        _, local = self.falar(lambda req, timeout: Resposta(b""))
        self.assertEqual(local.falas, ["Bom dia, senhor."])

    def test_texto_so_com_simbolos_nao_chama_o_fish(self):
        abrir = mock.Mock()
        self.falar(abrir, texto="🙂")
        abrir.assert_not_called()


if __name__ == "__main__":
    unittest.main()
