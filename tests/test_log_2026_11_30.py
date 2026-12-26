"""Regressão com as falas exatas do log de 2026-11-30 (plano fluxo-ferramentas, F0).

Rodar: JARVIS_SEM_MICROFONE=1 .venv/bin/python -m unittest tests.test_log_2026_11_30 -v
"""

import sys
import tomllib
import unittest
from pathlib import Path

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))

from jarvis_claps.acoes import acoes  # noqa: E402
from jarvis_claps.acoes import midia  # noqa: E402
from jarvis_claps.acoes import pc  # noqa: E402
from jarvis_claps.sessao import regras  # noqa: E402


class NaoPerturbe(unittest.TestCase):
    def test_desativo_nao_perturbe(self):  # já passava (regressão)
        self.assertEqual(pc.intencao("Desativo não perturbe"), "nao_perturbe_off")

    def test_desativa_ou_nao_perturbe(self):  # já passava (regressão)
        self.assertEqual(pc.intencao("Desativa ou não perturbe"), "nao_perturbe_off")

    def test_desativa_ou_nao_perturba(self):  # já passava (regressão)
        self.assertEqual(pc.intencao("Desativa ou não perturba"), "nao_perturbe_off")

    def test_desativa_o_modo_nao_truncado(self):
        self.assertEqual(pc.intencao("Desativa o modo não"), "nao_perturbe_off")

    def test_ativa_o_nao_truncado(self):
        self.assertEqual(pc.intencao("Ativa o não"), "nao_perturbe_on")

    def test_negacao_real_continua_bloqueando(self):  # já passava (regressão)
        self.assertIsNone(pc.intencao("Não desativa o não perturbe"))

    def test_desativa_modo_nao_perturbe_completo(self):  # já passava (regressão)
        self.assertEqual(pc.intencao("desativa o modo não perturbe"), "nao_perturbe_off")

    def test_nao_no_meio_continua_negacao(self):  # já passava (regressão)
        self.assertIsNone(pc.intencao("Desativa o não e abre o GitHub"))


class ConfirmacaoEnergia(unittest.TestCase):
    def test_sim_interrogacao_confirma(self):
        self.assertIs(pc.confirmacao_energia("Sim?", "desligar"), True)

    def test_ah_sim_e_e_serio_nao_confirmam(self):  # já passava (regressão)
        self.assertIsNone(pc.confirmacao_energia("Ah, sim?", "desligar"))
        self.assertIsNone(pc.confirmacao_energia("É sério?", "desligar"))

    def test_sim_desliga_o_notebook_e_desliga_continuam_true(self):  # já passava (regressão)
        self.assertIs(pc.confirmacao_energia("Sim, desliga o notebook", "desligar"), True)
        self.assertIs(pc.confirmacao_energia("Desliga", "desligar"), True)

    def test_sim_desliga_a_musica_nao_confirma(self):  # F1.7
        self.assertIsNone(pc.confirmacao_energia("Sim, desliga a música", "desligar"))

    def test_maquina_de_lavar_nao_e_o_pc(self):  # já passava (regressão; F1.8 não pode quebrar)
        self.assertIsNone(pc.intencao("Desliga a máquina de lavar"))


class Divisao(unittest.TestCase):
    def test_abre_abre_o_github_uma_parte(self):
        self.assertEqual(len(acoes.dividir_pedidos("Abre, abre o GitHub")), 1)

    def test_gagueira_com_vocativo_uma_parte(self):  # revisão F1.4
        partes = acoes.dividir_pedidos("Jarvis, abre, abre o GitHub")
        self.assertEqual(len(partes), 1, partes)
        self.assertIn("abre o GitHub", partes[0])

    def test_dois_pedidos_com_mesmo_verbo_continuam_dois(self):  # regressão
        self.assertEqual(len(acoes.dividir_pedidos("abre o chrome e abre o vscode")), 2)


class NaoTruncadoSemOu(unittest.TestCase):  # revisão F1.2: "ou não" é pergunta, não NP
    def test_liga_ou_nao_e_none(self):
        for frase in ("liga ou não", "desliga ou não"):
            with self.subTest(frase=frase):
                self.assertIsNone(pc.intencao(frase))

    def test_truncado_com_o_continua_np(self):
        self.assertEqual(pc.intencao("Ativa o não"), "nao_perturbe_on")
        self.assertEqual(pc.intencao("Desativa o modo não"), "nao_perturbe_off")


class Encerramento(unittest.TestCase):
    @staticmethod
    def _cfg():
        with open(PASTA / "config.toml", "rb") as f:
            return tomllib.load(f)

    def test_encerrar_ja(self):  # F1.5 aprovada
        self.assertTrue(regras.eh_encerramento(self._cfg(), "Encerrar já"))

    def test_negativos(self):
        cfg = self._cfg()
        for frase in ("encerra o chrome", "não encerra", "como encerra?"):
            with self.subTest(frase=frase):
                self.assertFalse(regras.eh_encerramento(cfg, frase))


class Midia(unittest.TestCase):
    def test_liga_a_musica_continuar(self):
        self.assertEqual(midia.intencao("Liga a música"), "continuar")

    def test_desliga_a_musica_pausar(self):
        self.assertEqual(midia.intencao("Desliga a música"), "pausar")

    def test_video(self):
        self.assertEqual(midia.intencao("liga o vídeo"), "continuar")
        self.assertEqual(midia.intencao("desliga o vídeo"), "pausar")

    def test_desliga_o_som_fora(self):
        self.assertIsNone(midia.intencao("desliga o som"))

    def test_desliga_o_notebook_nao_vira_midia(self):  # já passava (regressão)
        self.assertIsNone(midia.intencao("Desliga o notebook"))
        self.assertEqual(pc.intencao("Desliga o notebook"), "desligar")

    def test_pc_nao_pega_desliga_a_musica(self):  # já passava (regressão)
        self.assertIsNone(pc.intencao("Desliga a música"))


if __name__ == "__main__":
    unittest.main()
