"""Modo só nuvem: Whisper na CPU, Gemini sem reserva local, nada vai ao Ollama."""

import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA))

import claps  # noqa: E402
import llm_nuvem  # noqa: E402

CFG = {"servidor": {"porta": 8000, "modelo": "qwen3.5:4b", "max_tokens": 160,
                    "timeout_chat_s": 30, "system_prompt": "", "fuso": ""},
       "stt": {"backend": "local", "modelo": "large-v3-turbo", "device": "cuda",
               "compute_type": "int8_float16",
               "reserva": {"modelo": "small", "device": "cpu", "compute_type": "int8"}},
       "llm_nuvem": {"ativo": False, "estrategia": "economico", "pre_carregar_local": True}}


class AplicarSoNuvem(unittest.TestCase):
    def test_stt_na_cpu_com_o_modelo_da_reserva(self):
        st = claps.aplicar_so_nuvem(CFG)["stt"]
        self.assertEqual((st["modelo"], st["device"], st["compute_type"]), ("small", "cpu", "int8"))
        self.assertIsNone(st["reserva"])

    def test_nuvem_ligada_sem_pre_carregar_o_local(self):
        n = claps.aplicar_so_nuvem(CFG)["llm_nuvem"]
        self.assertEqual((n["ativo"], n["estrategia"], n["pre_carregar_local"]),
                         (True, "nuvem_primeiro", False))

    def test_nao_altera_o_config_original(self):
        claps.aplicar_so_nuvem(CFG)
        self.assertEqual(CFG["stt"]["device"], "cuda")
        self.assertFalse(CFG["llm_nuvem"]["ativo"])


class ConversarSoNuvem(unittest.TestCase):
    def setUp(self):
        nuvem = mock.Mock()
        nuvem.deve_usar.return_value = True
        nuvem.pedir.side_effect = llm_nuvem.SemNuvem()
        p = mock.patch.multiple(claps, _NUVEM=nuvem, _SO_NUVEM=True)
        p.start()
        self.addCleanup(p.stop)

    def test_falha_da_nuvem_nao_cai_para_o_local(self):
        with mock.patch.object(claps, "_requisitar") as local:
            with self.assertRaises(RuntimeError):
                claps.conversar(CFG, "oi")
        local.assert_not_called()

    def test_nuvem_respondendo_segue_normal(self):
        claps._NUVEM.pedir.side_effect = None
        claps._NUVEM.pedir.return_value = {"content": "Olá, senhor."}
        with mock.patch.object(claps, "_requisitar") as local:
            self.assertEqual(claps.conversar(CFG, "oi"), "Olá, senhor.")
        local.assert_not_called()


if __name__ == "__main__":
    unittest.main()
