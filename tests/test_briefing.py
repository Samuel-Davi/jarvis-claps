"""Testes do briefing do dia ("Bom dia, Jarvis"), sem rede nem microfone."""

import copy
import sys
import unittest
import warnings
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

PASTA = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PASTA / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import briefing  # noqa: E402
from jarvis_claps.acoes import lembretes  # noqa: E402
from jarvis_claps.integracoes import tempo  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

FUSO = ZoneInfo("America/Manaus")


def repo_falso(pendentes=()):
    """Repositório de lembretes em memória: só lista; o resto é no-op."""
    repo = mock.MagicMock()
    repo.listar_pendentes.return_value = list(pendentes)
    repo.listar_vencidos.return_value = []
    return repo


FALA_TEMPO = "Hoje em Manaus, máxima de 33 graus e 60% de chance de chuva."


class TestIntencao(unittest.TestCase):
    def test_positivas(self):
        for frase in ["Bom dia", "Bom dia, Jarvis!", "Jarvis, bom dia", "Oi Jarvis, bom dia",
                      "bom dia, senhor", "Me dá o briefing", "Qual o resumo do dia?",
                      "resumo do meu dia", "Como está meu dia?", "como vai ser o meu dia"]:
            with self.subTest(frase=frase):
                self.assertTrue(briefing.intencao(frase))

    def test_negativas(self):
        for frase in ["Bom dia, abre o chrome", "bom dia pra você também, que horas são?",
                      "não quero o resumo do dia", "como está o tempo?", "que dia é hoje?",
                      "o dia está bom", ""]:
            with self.subTest(frase=frase):
                self.assertFalse(briefing.intencao(frase))


class TestPartes(unittest.TestCase):
    def setUp(self):
        self.agora = datetime(2026, 12, 15, 8, 0, tzinfo=FUSO)

    def ts(self, **delta):
        return (self.agora + timedelta(**delta)).timestamp()

    def test_lembretes_so_de_hoje_e_futuros(self):
        itens = [(self.ts(hours=-1), "passou"), (self.ts(hours=7), "tomar remédio"),
                 (self.ts(hours=10, minutes=30), "ligar"), (self.ts(days=1), "amanhã")]
        self.assertEqual(briefing.lembretes_hoje(itens, self.agora),
                         "Hoje você tem 2 lembretes; o próximo às 15h: tomar remédio.")

    def test_um_lembrete_com_minutos(self):
        self.assertEqual(briefing.lembretes_hoje([(self.ts(hours=2, minutes=5), "aula")], self.agora),
                         "Hoje você tem 1 lembrete, às 10h05: aula.")

    def test_sem_lembretes_de_hoje(self):
        self.assertIsNone(briefing.lembretes_hoje([(self.ts(days=2), "x")], self.agora))
        self.assertIsNone(briefing.lembretes_hoje([], self.agora))

    def test_montar_pula_vazios(self):
        self.assertEqual(briefing.montar(["A.", None, " ", "B."]), "A. B.")
        self.assertIn("Não consegui", briefing.montar([None, None]))


class TestBriefingNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        tempo.limpar_cache()
        self.cfg = copy.deepcopy(CFG)
        self.cfg["tempo"]["ativo"] = True

    def tearDown(self):
        tempo.limpar_cache()

    def rodar(self, falas, pendentes=()):
        repo = repo_falso(pendentes)
        with mock.patch.object(tempo, "atender", return_value=FALA_TEMPO) as m_tempo, \
                mock.patch.object(lembretes, "abrir", return_value=repo):
            saida, _, ao_llm = rodar_sessao(self.cfg, falas)
        return saida, ao_llm, m_tempo

    def test_bom_dia_fala_tempo_e_lembretes_sem_llm_e_privado(self):
        daqui = datetime.now(FUSO) + timedelta(minutes=5)
        if daqui.date() != datetime.now(FUSO).date():
            self.skipTest("perto da meia-noite: o lembrete cairia amanhã")
        saida, ao_llm, m_tempo = self.rodar(
            ["Bom dia, Jarvis", "tchau"],
            pendentes=[lembretes.Lembrete(1, daqui.timestamp(), "beber água", False, "lembrete")])
        self.assertEqual(ao_llm, [])
        self.assertEqual(m_tempo.call_args.args[1], "hoje")
        self.assertIn("turno: briefing", saida)
        self.assertIn("(resposta privada; fora do log)", saida)
        self.assertNotIn("beber água", saida)  # lembrete nunca no log

    def test_tempo_fora_do_ar_some_da_fala(self):
        with mock.patch.object(tempo, "atender", return_value=tempo.ERRO_FALADO), \
                mock.patch.object(lembretes, "abrir",
                                  return_value=repo_falso()), \
                mock.patch.object(briefing, "montar", wraps=briefing.montar) as m_montar:
            rodar_sessao(self.cfg, ["resumo do dia", "tchau"])
        partes = m_montar.call_args_list[-1].args[0]
        self.assertNotIn(tempo.ERRO_FALADO, partes)

    def test_briefing_desligado_por_partes(self):
        self.cfg["briefing"] = {"tempo": False, "lembretes": False}
        saida, ao_llm, m_tempo = self.rodar(["bom dia", "tchau"])
        m_tempo.assert_not_called()
        self.assertEqual(ao_llm, [])
        self.assertIn("turno: briefing", saida)

    def test_bom_dia_com_outro_pedido_nao_e_briefing(self):
        saida, ao_llm, _ = self.rodar(["bom dia, me conta uma piada", "tchau"])
        self.assertNotIn("turno: briefing", saida)
        self.assertEqual(ao_llm, ["bom dia, me conta uma piada"])


if __name__ == "__main__":
    unittest.main()
