"""Correções do log de 2026-11-24: encerrar com "obrigado" no fim, "pode repetir?"
local (repete a última fala igual, sem o LLM) e texto com confiança baixa do Whisper
("Xem xong") respondido com "Não entendi" em vez de ir ao LLM.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import sys
import unittest
import warnings
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.sessao.regras import FiltroTranscricao, eh_encerramento, eh_repetir  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402


def falas_do_jarvis(saida: str) -> list[str]:
    return [l[len("Jarvis: "):] for l in saida.splitlines() if l.startswith("Jarvis: ")]


class TestEncerrarAgradecendo(unittest.TestCase):
    def test_agradecimento_depois_da_frase(self):
        for t in ("Por hoje é só, Jarvis, obrigado", "Tchau, valeu", "Só isso, obrigada",
                  "Até amanhã, Jarvis, brigado"):
            self.assertTrue(eh_encerramento(CFG, t), t)

    def test_agradecimento_sozinho_ou_com_negacao_nao_encerra(self):
        for t in ("Obrigado", "Valeu", "Não, por hoje é só, obrigado",
                  "Por hoje é só obrigado pela ajuda com o código"):
            self.assertFalse(eh_encerramento(CFG, t), t)


class TestEhRepetir(unittest.TestCase):
    def test_formas(self):
        for t in ("Pode repetir, por favor?", "Jarvis, repete aí", "Repete", "De novo",
                  "Você pode repetir?", "Fala de novo", "Não ouvi"):
            self.assertTrue(eh_repetir(t), t)

    def test_nao_e_pedido_de_repetir(self):
        for t in ("Repete o que eu disse ao contrário", "Fala de novo a receita de bolo",
                  "Como faço para repetir um comando no terminal", "Tchau"):
            self.assertFalse(eh_repetir(t), t)


class TestIncerta(unittest.TestCase):
    def test_limiar(self):
        f = FiltroTranscricao(CFG)
        self.assertTrue(f.incerta({"text": "Xem xong", "logprob": -1.1}))
        self.assertFalse(f.incerta({"text": "abre o terminal", "logprob": -0.45}))
        self.assertFalse(f.incerta({"text": "sem medida"}))  # STT do servidor não mede

    def test_limiar_do_config(self):
        cfg = copy.deepcopy(CFG)
        cfg["filtro"]["min_logprob"] = -1.5
        self.assertFalse(FiltroTranscricao(cfg).incerta({"logprob": -1.1}))


class TestFluxo(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)

    def test_repetir_fala_igual_sem_llm(self):
        saida, _, ao_llm = rodar_sessao(CFG, ["O que é DNS", "Pode repetir, por favor?", "tchau"])
        self.assertEqual(ao_llm, ["O que é DNS"])  # o "repetir" não vai ao LLM
        falas = falas_do_jarvis(saida)
        self.assertEqual(falas.count("Resposta do modelo."), 2)
        self.assertIn("turno: repetir", saida)

    def test_incerto_pede_para_repetir(self):
        saida, executados, ao_llm = rodar_sessao(
            CFG, [{"text": "Xem xong", "logprob": -1.2}, "tchau"])
        self.assertEqual((executados, ao_llm), ([], []))
        self.assertIn("turno: incerto", saida)
        self.assertIn(claps.NAO_ENTENDI, falas_do_jarvis(saida))

    def test_repetir_depois_do_nao_entendi_repete_a_resposta(self):
        saida, _, _ = rodar_sessao(CFG, ["O que é DNS", {"text": "Xem xong", "logprob": -1.2},
                                         "repete", "tchau"])
        self.assertEqual(falas_do_jarvis(saida).count("Resposta do modelo."), 2)

    def test_encerra_agradecendo(self):
        saida, _, ao_llm = rodar_sessao(CFG, ["Por hoje é só, Jarvis, obrigado"])
        self.assertEqual(ao_llm, [])
        self.assertIn("Sessão encerrada (pedido)", saida)


if __name__ == "__main__":
    unittest.main()
