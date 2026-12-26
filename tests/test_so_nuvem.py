"""Modo só nuvem: Whisper na CPU, Gemini sem reserva local, nada vai ao Ollama."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.llm import llm_nuvem  # noqa: E402
from jarvis_claps.llm import rag_fts  # noqa: E402
from jarvis_claps.integracoes import routinely  # noqa: E402
from microfone_falso import trocar  # noqa: E402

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
        p = mock.patch.multiple(cliente_llm, _NUVEM=nuvem, _SO_NUVEM=True)
        p.start()
        self.addCleanup(p.stop)

    def test_falha_da_nuvem_nao_cai_para_o_local(self):
        with mock.patch.object(cliente_llm, "_requisitar") as local:
            with self.assertRaises(RuntimeError):
                claps.conversar(CFG, "oi")
        local.assert_not_called()

    def test_nuvem_respondendo_segue_normal(self):
        cliente_llm._NUVEM.pedir.side_effect = None
        cliente_llm._NUVEM.pedir.return_value = {"content": "Olá, senhor."}
        with mock.patch.object(cliente_llm, "_requisitar") as local:
            self.assertEqual(claps.conversar(CFG, "oi"), "Olá, senhor.")
        local.assert_not_called()


class MainCriaClientes(unittest.TestCase):
    """Segurança da Fase R3: o setup de main() grava a nuvem e o Routinely no dono
    (cliente_llm), na ordem nuvem -> carregar_stt -> Routinely, e claps não guarda cópia."""

    def test_main_deixa_nuvem_e_routinely_em_cliente_llm(self):
        nuvem, rt = mock.Mock(modelo="gemini-teste"), mock.Mock()
        visto = {}

        def stt(cfg, verboso):  # o LLM vai para a GPU antes do Whisper: a nuvem já existe aqui
            visto["stt"] = (cliente_llm._NUVEM, cliente_llm._ROUTINELY)

        def escuta(cfg, verboso, voz, **kw):
            visto["escuta"] = (cliente_llm._NUVEM, cliente_llm._ROUTINELY, claps._NUVEM)

        cfg = {"servidor": {"fuso": "", "modelo": "qwen3.5:4b"}, "sessao": {"ativo": False}}
        env = {k: v for k, v in os.environ.items() if k != "JARVIS_SO_NUVEM"}
        with mock.patch.multiple(cliente_llm, _NUVEM=None, _ROUTINELY=None, _SO_NUVEM=False), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(sys, "argv", ["claps.py", "--sem-tela"]), \
                mock.patch.object(claps.signal, "signal"), \
                mock.patch.object(claps.shutil, "which", return_value="/usr/bin/x"), \
                mock.patch.object(llm_nuvem, "cliente", return_value=nuvem), \
                mock.patch.object(routinely, "cliente", return_value=rt), \
                mock.patch.object(rag_fts, "iniciar_indexacao", return_value=None), \
                trocar("carregar_config", return_value=cfg), \
                trocar("testar_servidor", return_value=True), \
                trocar("carregar_stt", side_effect=stt), \
                trocar("carregar_voz", return_value=None), \
                trocar("modo_escuta", side_effect=escuta), \
                mock.patch("builtins.print"):
            claps.main()
            self.assertIs(cliente_llm._NUVEM, nuvem)
            self.assertIs(cliente_llm._ROUTINELY, rt)
            self.assertIsNotNone(claps._NUVEM)
        self.assertEqual(visto["stt"], (nuvem, None))  # nuvem antes do STT; Routinely depois
        self.assertEqual(visto["escuta"], (nuvem, rt, nuvem))
        rt.iniciar.assert_called_once()
        for nome in claps._GLOBAIS_VIVAS:  # nenhuma cópia em claps (o __getattr__ lê o dono)
            self.assertNotIn(nome, vars(claps))
        self.assertIsNone(cliente_llm._NUVEM)  # restaurado


if __name__ == "__main__":
    unittest.main()
