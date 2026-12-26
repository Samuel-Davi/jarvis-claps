"""Agenda filtrada pela pergunta ("à noite", "a partir das 4 da tarde"), agenda inteira
na memória (o LLM não inventa o "mais um compromisso") e texto em outro alfabeto
tratado como transcrição incerta. Sessão com o microfone falso; sem rede.

Rodar: .venv/bin/python -I -m unittest discover -s tests -v
"""

import copy
import sys
import tempfile
import unittest
import warnings
from datetime import date
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from jarvis_claps.acoes import agenda  # noqa: E402
from jarvis_claps import cli as claps  # noqa: E402
from jarvis_claps.llm import cliente_llm  # noqa: E402
from jarvis_claps.integracoes import routinely  # noqa: E402
from jarvis_claps.sessao.regras import FiltroTranscricao, eh_encerramento  # noqa: E402
from test_sessao_fluxo import CFG, rodar_sessao  # noqa: E402

DIA = date(2026, 11, 24)
DADOS = {"blocks": [
    {"start": "07:00", "end": "08:00", "title": "Tempo com Deus", "done": False},
    {"start": "08:00", "end": "09:00", "title": "Vagas", "done": False},
    {"start": "09:00", "end": "10:00", "title": "Grafolão", "done": False},
    {"start": "10:00", "end": "11:00", "title": "Reunião", "done": False}],
    "commitments": [
        {"start": "14:00", "end": "16:00", "title": "Ciência de Dados"},
        {"start": "16:00", "end": "18:00", "title": "Cibersegurança"},
        {"start": "18:15", "end": "21:15", "title": "Web Academy"}],
    "tasksDue": [{"title": "Relatório", "done": False}]}


class TestPeriodo(unittest.TestCase):
    def test_formas(self):
        casos = {
            "o que eu tenho hoje a partir das 4 da tarde?": (960, 1440, "a partir das dezesseis horas"),
            "o que tenho a partir das quatro da tarde": (960, 1440, "a partir das dezesseis horas"),
            "o que tenho depois das 18h30": (1110, 1440, "a partir das dezoito e meia"),
            "o que eu tenho até as 10": (0, 600, "até as dez horas"),
            "o que eu tenho à noite": (1080, 1440, "à noite"),
            "quais compromissos de tarde": (720, 1080, "à tarde"),
            "o que tenho de manhã": (300, 720, "de manhã"),
            "o que ainda tenho hoje": (600, 1440, "a partir de agora"),
        }
        for texto, esperado in casos.items():
            self.assertEqual(agenda.periodo(texto, 600), esperado, texto)

    def test_sem_periodo(self):
        for texto in ("o que eu tenho hoje", "boa tarde, o que eu tenho hoje", "boa noite"):
            self.assertIsNone(agenda.periodo(texto, 600), texto)

    def test_intencao_com_periodo(self):
        self.assertEqual(agenda.intencao("Eu só quero saber o que eu tenho à noite"), "hoje")
        self.assertEqual(agenda.intencao("quais compromissos de tarde"), "hoje")
        # afirmação sobre a noite não é pergunta da agenda
        self.assertIsNone(agenda.intencao("eu tenho prova à noite, me ajuda"))
        self.assertIsNone(agenda.intencao("Qual é esse outro compromisso?"))


class TestResumoComJanela(unittest.TestCase):
    def test_noite(self):
        t = routinely.resumo(DADOS, None, DIA, janela=(1080, 1440, "à noite"))
        self.assertEqual(t, "Hoje à noite o senhor tem Web Academy das dezoito e quinze "
                            "às vinte e uma e quinze.")

    def test_a_partir_das_16(self):
        t = routinely.resumo(DADOS, None, DIA, janela=agenda.periodo("a partir das 4 da tarde", 0))
        self.assertTrue(t.startswith("Hoje a partir das dezesseis horas o senhor tem "
                                     "Cibersegurança"), t)
        self.assertIn("Web Academy", t)
        self.assertNotIn("Ciência de Dados", t)  # termina às 16h
        self.assertNotIn("Prazo", t)

    def test_periodo_vazio(self):
        t = routinely.resumo(DADOS, None, DIA, janela=(0, 360, "até as seis horas"))
        self.assertEqual(t, "Hoje até as seis horas o senhor não tem nada marcado.")

    def test_lista_completa(self):
        t = routinely.lista_completa(DADOS, None, DIA)
        for titulo in ("Tempo com Deus", "Reunião", "Web Academy 18:15–21:15", "Relatório"):
            self.assertIn(titulo, t)
        self.assertIn("não há mais nada", t)


class _Falso:
    def __init__(self, dados):
        self.dados = dados

    def obter(self, dia, espera_s=8.0):
        return self.dados


class TestNaSessao(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(routinely, "arquivo_estado",
                              lambda: Path(self.tmp.name) / "ultimo_resumo"),
            mock.patch.object(claps.agenda, "carregar_agenda", lambda _c: None),
            mock.patch.object(routinely, "agora_minutos", lambda _a: 0),  # dia inteiro
        ]
        for p in self.patches:
            p.start()
        cliente_llm._ROUTINELY = _Falso(DADOS)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["routinely"]["resumo_primeira_sessao"] = False

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()
        cliente_llm._ROUTINELY = None

    def test_pergunta_filtrada_e_agenda_inteira_na_memoria(self):
        saida, _, ao_llm = rodar_sessao(self.cfg, ["o que eu tenho hoje à noite",
                                                   "qual é esse outro compromisso", "tchau"])
        self.assertIn("Jarvis: Hoje à noite o senhor tem Web Academy", saida)
        self.assertEqual(ao_llm, ["qual é esse outro compromisso"])

    def test_memoria_recebe_a_lista_completa(self):
        registros = []
        real = claps.Memoria.registrar

        def registrar(self_, pergunta, resposta):
            registros.append(resposta)
            real(self_, pergunta, resposta)
        with mock.patch.object(claps.Memoria, "registrar", registrar):
            rodar_sessao(self.cfg, ["o que eu tenho hoje à noite", "tchau"])
        self.assertEqual(len(registros), 1)
        self.assertIn("Tempo com Deus 07:00–08:00", registros[0])  # fora da fala, na memória
        self.assertIn("não adiciona nem muda", registros[0])


class TestOutroAlfabeto(unittest.TestCase):
    def test_incerta(self):
        f = FiltroTranscricao(CFG)  # idioma fixo "pt"
        self.assertTrue(f.incerta({"text": "Tá bom, 모르겠어", "logprob": -0.4}))
        self.assertFalse(f.incerta({"text": "Tá bom, você é ótimo", "logprob": -0.4}))


class TestEncerrar(unittest.TestCase):
    def test_obrigado_por_hoje(self):
        self.assertTrue(eh_encerramento(CFG, "Tá bom, Jarvis, obrigado por hoje"))


if __name__ == "__main__":
    unittest.main()
